"""Ultra-fast YOLO11n ONNX Runtime object detector (0 VRAM, ~25-45ms/frame)."""

import io
from pathlib import Path
import threading
import time
import numpy as np
from PIL import Image
import onnxruntime as ort

COCO_CLASSES = [
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat",
    "traffic light", "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat",
    "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "backpack",
    "umbrella", "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball",
    "kite", "baseball bat", "baseball glove", "skateboard", "surfboard", "tennis racket",
    "bottle", "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple",
    "sandwich", "orange", "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair",
    "couch", "potted plant", "bed", "dining table", "toilet", "tv", "laptop", "mouse",
    "remote", "keyboard", "cell phone", "microwave", "oven", "toaster", "sink",
    "refrigerator", "book", "clock", "vase", "scissors", "teddy bear", "hair drier",
    "toothbrush",
]


class Yolo11Detector:
    def __init__(self, model_path: Path):
        self._model_path = Path(model_path)
        self._lock = threading.Lock()
        self._sess = None
        self._input_name = "images"

    def _ensure_loaded(self):
        if self._sess is not None:
            return
        with self._lock:
            if self._sess is not None:
                return
            if not self._model_path.exists():
                raise FileNotFoundError(f"Missing YOLO11 model: {self._model_path}")
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 6
            opts.inter_op_num_threads = 1
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            self._sess = ort.InferenceSession(
                str(self._model_path),
                sess_options=opts,
                providers=["CPUExecutionProvider"],
            )
            self._input_name = self._sess.get_inputs()[0].name

    @staticmethod
    def _nms(boxes: np.ndarray, scores: np.ndarray, iou_thresh: float = 0.45):
        x1, y1, x2, y2 = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
        areas = np.maximum(0.0, x2 - x1) * np.maximum(0.0, y2 - y1)
        order = scores.argsort()[::-1]
        keep = []
        while order.size > 0:
            i = order[0]
            keep.append(i)
            if order.size == 1:
                break
            xx1 = np.maximum(x1[i], x1[order[1:]])
            yy1 = np.maximum(y1[i], y1[order[1:]])
            xx2 = np.minimum(x2[i], x2[order[1:]])
            yy2 = np.minimum(y2[i], y2[order[1:]])
            inter = np.maximum(0.0, xx2 - xx1) * np.maximum(0.0, yy2 - yy1)
            iou = inter / (areas[i] + areas[order[1:]] - inter + 1e-6)
            order = order[1:][iou <= iou_thresh]
        return keep

    def detect(self, jpeg_bytes: bytes, target: str = "", conf_thresh: float = 0.34, rotate: int = 0) -> dict:
        t0 = time.monotonic()
        try:
            self._ensure_loaded()
            im = Image.open(io.BytesIO(jpeg_bytes)).convert("RGB")
            if rotate == 90:
                im = im.transpose(Image.ROTATE_270)  # 90 deg clockwise (J6 sensor -> portrait)
            orig_w, orig_h = im.size

            # Letterbox to 640x640 preserving aspect ratio
            size = 640
            scale = min(size / orig_w, size / orig_h)
            nw, nh = int(round(orig_w * scale)), int(round(orig_h * scale))
            pad_x = (size - nw) // 2
            pad_y = (size - nh) // 2

            resized = im.resize((nw, nh), Image.BILINEAR)
            canvas = Image.new("RGB", (size, size), (114, 114, 114))
            canvas.paste(resized, (pad_x, pad_y))

            arr = np.asarray(canvas, dtype=np.float32) * (1.0 / 255.0)
            blob = np.transpose(arr, (2, 0, 1))[None, ...]  # [1, 3, 640, 640]

            out = self._sess.run(None, {self._input_name: blob})[0][0]  # [84, 8400]
            out = out.T  # [8400, 84]

            cls_scores = out[:, 4:]
            cls_ids = np.argmax(cls_scores, axis=1)
            confs = cls_scores[np.arange(cls_scores.shape[0]), cls_ids]

            mask = confs >= conf_thresh
            if not np.any(mask):
                ms = int((time.monotonic() - t0) * 1000)
                return {
                    "ok": True,
                    "objects": [],
                    "scene": "NO TARGETS IN VIEW",
                    "model": "YOLO11N TURBO",
                    "ms": ms,
                }

            filt = out[mask]
            f_ids = cls_ids[mask]
            f_confs = confs[mask]

            cx, cy, bw, bh = filt[:, 0], filt[:, 1], filt[:, 2], filt[:, 3]
            x1 = (cx - bw * 0.5 - pad_x) / scale
            y1 = (cy - bh * 0.5 - pad_y) / scale
            x2 = (cx + bw * 0.5 - pad_x) / scale
            y2 = (cy + bh * 0.5 - pad_y) / scale
            boxes = np.stack([x1, y1, x2, y2], axis=1)

            keep = self._nms(boxes, f_confs, iou_thresh=0.45)
            tgt = (target or "").strip().lower()

            objects = []
            for idx in keep[:10]:
                cid = int(f_ids[idx])
                name = COCO_CLASSES[cid] if 0 <= cid < len(COCO_CLASSES) else f"obj_{cid}"
                if tgt and tgt not in name.lower():
                    continue
                bx1 = max(0.0, min(1.0, float(boxes[idx, 0]) / orig_w))
                by1 = max(0.0, min(1.0, float(boxes[idx, 1]) / orig_h))
                bx2 = max(0.0, min(1.0, float(boxes[idx, 2]) / orig_w))
                by2 = max(0.0, min(1.0, float(boxes[idx, 3]) / orig_h))
                if (bx2 - bx1) < 0.02 or (by2 - by1) < 0.02:
                    continue
                pct = int(round(float(f_confs[idx]) * 100))
                objects.append({
                    "label": f"{name.upper()} {pct}%",
                    "box": [round(bx1, 4), round(by1, 4), round(bx2, 4), round(by2, 4)],
                })

            ms = int((time.monotonic() - t0) * 1000)
            if objects:
                uniq = list(dict.fromkeys(o["label"].rsplit(" ", 1)[0] for o in objects))
                scene = "TURBO LOCK: " + ", ".join(uniq[:5])
            else:
                scene = f"HUNTING {tgt.upper()}..." if tgt else "SCANNING FIELD..."

            return {
                "ok": True,
                "objects": objects,
                "scene": scene,
                "model": "YOLO11N TURBO",
                "ms": ms,
            }
        except Exception as e:
            return {
                "ok": False,
                "objects": [],
                "scene": f"TURBO ERR: {e}",
                "model": "YOLO11N TURBO",
                "ms": int((time.monotonic() - t0) * 1000),
            }
