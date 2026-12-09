package com.krish.friday;

import android.Manifest;
import android.app.Activity;
import android.app.KeyguardManager;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.os.BatteryManager;
import android.os.CancellationSignal;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.os.StatFs;
import android.net.Uri;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.ImageFormat;
import android.graphics.Matrix;
import android.graphics.Paint;
import android.graphics.Rect;
import android.graphics.RectF;
import android.graphics.Typeface;
import android.graphics.YuvImage;
import android.graphics.drawable.GradientDrawable;
import android.hardware.Camera;
import android.hardware.fingerprint.FingerprintManager;
import android.media.AudioAttributes;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.MediaPlayer;
import android.media.MediaRecorder;
import android.media.audiofx.AcousticEchoCanceler;
import android.media.audiofx.AutomaticGainControl;
import android.media.audiofx.NoiseSuppressor;
import android.os.Build;
import android.os.Bundle;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.provider.Settings;
import android.util.Base64;
import android.view.Gravity;
import android.view.SurfaceHolder;
import android.view.SurfaceView;
import android.view.View;
import android.view.WindowManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

@SuppressWarnings("deprecation")
public class MainActivity extends Activity {
    private static final String FRIDAY_URL = "http://YOUR-LAPTOP.tailnet.ts.net:8899/";
    private static final int SAMPLE_RATE = 16000;

    private FrameLayout rootLayout;
    private WebView webView;
    private MediaPlayer mediaPlayer;

    // Unified Always-On Wake Word + Direct Command Audio State
    private volatile boolean appAlive = true;
    private volatile boolean activityVisible = true;
    private volatile boolean wakeEnabled = true;
    private volatile boolean aiSleeping = false;
    private volatile boolean directListenRequested = false;
    private volatile boolean abortWakeCapture = false;
    private volatile boolean stopCurrentCapture = false;
    private volatile boolean isPlayingTts = false;
    private volatile long muteMicUntilMs = 0L;
    private volatile boolean followUpAfterAudio = false;
    private volatile boolean inConversation = false;
    private volatile boolean inSleepHub = false;
    private volatile boolean screenOffSleep = false;
    private volatile long enteredSleepHubAtMs = 0L;
    private volatile boolean bioLockEnabled = true;
    private volatile boolean fpListening = false;
    private int fpRetryCount = 0;
    private CancellationSignal fpCancelSignal = null;
    private Runnable fpArmRunnable = null;
    private static final int REQ_PIN_UNLOCK = 202;
    private volatile double learnedAmbientRms = 220.0;
    private volatile HttpURLConnection activeWakeConn = null;
    private Thread audioLoopThread = null;
    private PowerManager.WakeLock cpuWakeLock = null;
    private BroadcastReceiver powerReceiver = null;
    private final Handler mainHandler = new Handler(Looper.getMainLooper());

    // Camera overlay
    private FrameLayout camOverlay;
    private Camera camera;
    private String pendingVisionUrl = null;
    private volatile boolean liveVisionActive = false;
    private volatile boolean liveVisionPaused = false;
    private volatile boolean liveFrameBusy = false;
    private volatile String liveVisionEngine = "turbo";
    private final ExecutorService liveExec = Executors.newSingleThreadExecutor();
    private volatile String liveVisionTarget = "";
    private LiveHudOverlayView liveHudView = null;
    private TextView liveTopHud = null;
    private TextView liveSceneHud = null;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        if (Build.VERSION.SDK_INT >= 27) {
            setShowWhenLocked(true);
            setTurnScreenOn(true);
        }
        getWindow().addFlags(
                WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON
                        | WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED
                        | WindowManager.LayoutParams.FLAG_DISMISS_KEYGUARD
                        | WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON
        );
        getWindow().setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_STATE_ALWAYS_HIDDEN);
        try {
            KeyguardManager km = (KeyguardManager) getSystemService(Context.KEYGUARD_SERVICE);
            if (km != null && Build.VERSION.SDK_INT >= 26) {
                km.requestDismissKeyguard(this, null);
            }
        } catch (Exception ignored) {}

        setupPowerButtonSleepHub();

        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED
                || checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO, Manifest.permission.CAMERA}, 101);
        }

        rootLayout = new FrameLayout(this);
        rootLayout.setBackgroundColor(Color.BLACK);

        webView = new WebView(this);
        webView.setBackgroundColor(Color.BLACK);
        WebSettings ws = webView.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        ws.setCacheMode(WebSettings.LOAD_NO_CACHE);
        ws.setMediaPlaybackRequiresUserGesture(false);

        webView.addJavascriptInterface(new FridayBridge(), "FridayNative");
        webView.setWebChromeClient(new WebChromeClient());
        webView.setWebViewClient(new WebViewClient() {
            @Override
            public void onReceivedError(WebView view, WebResourceRequest req, WebResourceError err) {
                if (req.isForMainFrame()) {
                    showOfflinePage();
                }
            }
        });

        rootLayout.addView(webView, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT));
        setContentView(rootLayout);
        webView.loadUrl(FRIDAY_URL);
        startAlwaysOnAudioLoop();
    }

    private void showOfflinePage() {
        String html = "<html><body style='background:#000;color:#00e5ff;font-family:sans-serif;display:flex;flex-direction:column;align-items:center;justify-content:center;height:100vh;text-align:center;padding:24px;'>"
                + "<div style='font-size:20px;font-weight:900;letter-spacing:4px;margin-bottom:10px;'>FRIDAY // STANDBY</div>"
                + "<div style='color:#6b8ba8;font-size:12px;margin-bottom:22px;'>Waiting for Tailscale mesh link to your laptop (auto-retrying every 3s)...</div>"
                + "<button onclick=\"location.href='" + FRIDAY_URL + "'\" style='background:#052538;border:1px solid #00e5ff;color:#00e5ff;padding:12px 26px;border-radius:999px;font-weight:800;letter-spacing:2px;margin-bottom:14px;'>RECONNECT NOW</button>"
                + "<div style='display:flex;gap:10px;'>"
                + "<button onclick=\"FridayNative.openTailscale()\" style='background:#07131e;border:1px solid #ffaa00;color:#ffaa00;padding:8px 14px;border-radius:8px;font-size:11px;font-weight:700;'>TAILSCALE</button>"
                + "<button onclick=\"FridayNative.openSettings()\" style='background:#07131e;border:1px solid #527391;color:#8cb4d6;padding:8px 14px;border-radius:8px;font-size:11px;font-weight:700;'>SETTINGS</button>"
                + "</div>"
                + "<script>setTimeout(function(){location.href='" + FRIDAY_URL + "';}, 3000);</script>"
                + "</body></html>";
        webView.loadDataWithBaseURL(null, html, "text/html", "utf-8", null);
    }

    @Override
    protected void onResume() {
        super.onResume();
        activityVisible = true;
        if (webView != null) {
            String u = webView.getUrl();
            if (u == null || !u.startsWith("http://YOUR-LAPTOP.tailnet.ts.net:8899")) {
                webView.loadUrl(FRIDAY_URL);
            } else if (inSleepHub) {
                evalJs("window.hideStarkKeyboard && window.hideStarkKeyboard(); window.enterFridaySleep && window.enterFridaySleep(true);");
            }
        }
        if (inSleepHub && !screenOffSleep && bioLockEnabled) {
            fpRetryCount = 0;
            startFingerprintListening();
        }
    }

    @Override
    protected void onPause() {
        activityVisible = false;
        stopFingerprintListening();
        super.onPause();
    }

    private void evalJs(final String script) {
        runOnUiThread(new Runnable() {
            @Override
            public void run() {
                if (webView != null) {
                    webView.evaluateJavascript(script, null);
                }
            }
        });
    }

    private void setupPowerButtonSleepHub() {
        try {
            PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
            if (pm != null && cpuWakeLock == null) {
                cpuWakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "friday:cpulock");
                cpuWakeLock.setReferenceCounted(false);
                cpuWakeLock.acquire();
            }
        } catch (Exception ignored) {}

        powerReceiver = new BroadcastReceiver() {
            @Override
            public void onReceive(Context context, Intent intent) {
                if (intent == null) return;
                String act = intent.getAction();

                if (Intent.ACTION_SCREEN_OFF.equals(act)) {
                    long now = System.currentTimeMillis();
                    // Stage 2: Already on Stark Lock Screen (Sleep Hub) -> let physical Power button turn display completely OFF!
                    if (inSleepHub && !screenOffSleep && (now - enteredSleepHubAtMs) > 1200L) {
                        screenOffSleep = true;
                        stopFingerprintListening();
                        mainHandler.removeCallbacksAndMessages(null);
                        setKeepScreenOn(false);
                        return;
                    }
                    // Debounce rapid duplicate broadcast
                    if (screenOffSleep) {
                        return;
                    }
                    // Stage 1: On Full HUD -> press Power to enter Stark Lock Screen (Sleep Hub)
                    inSleepHub = true;
                    screenOffSleep = false;
                    enteredSleepHubAtMs = now;
                    setKeepScreenOn(true);
                    setSleepHubBrightness(true);
                    evalJs("window.hideStarkKeyboard && window.hideStarkKeyboard(); window.enterFridaySleep && window.enterFridaySleep(true);");
                    mainHandler.removeCallbacksAndMessages(null);
                    mainHandler.postDelayed(new Runnable() {
                        @Override
                        public void run() {
                            if (!screenOffSleep && inSleepHub) {
                                wakeScreenImmediate();
                                evalJs("window.enterFridaySleep && window.enterFridaySleep(true);");
                                startFingerprintListening();
                            }
                        }
                    }, 260L);
                    mainHandler.postDelayed(new Runnable() {
                        @Override
                        public void run() {
                            if (screenOffSleep || !inSleepHub) return;
                            PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
                            if (pm != null && !pm.isInteractive()) {
                                wakeScreenImmediate();
                            }
                            evalJs("window.enterFridaySleep && window.enterFridaySleep(true);");
                            startFingerprintListening();
                        }
                    }, 650L);
                } else if (Intent.ACTION_SCREEN_ON.equals(act)) {
                    // Stage 3: Screen was completely OFF -> pressing Power wakes straight onto Stark Lock Screen (Sleep Hub)!
                    if (screenOffSleep) {
                        screenOffSleep = false;
                        inSleepHub = true;
                        enteredSleepHubAtMs = System.currentTimeMillis();
                        setKeepScreenOn(true);
                        setSleepHubBrightness(true);
                        evalJs("window.hideStarkKeyboard && window.hideStarkKeyboard(); window.enterFridaySleep && window.enterFridaySleep(true);");
                        mainHandler.postDelayed(new Runnable() {
                            @Override
                            public void run() { startFingerprintListening(); }
                        }, 220L);
                    }
                } else if (Intent.ACTION_USER_PRESENT.equals(act)) {
                    // Unlocked via rear fingerprint while display was off -> open full FRIDAY HUD seamlessly!
                    if (inSleepHub || screenOffSleep) {
                        stopFingerprintListening();
                        screenOffSleep = false;
                        inSleepHub = false;
                        setKeepScreenOn(true);
                        setSleepHubBrightness(false);
                        pulseHapticPattern(new long[]{0, 16, 48, 28});
                        evalJs("window.onFridayBioUnlock && window.onFridayBioUnlock('BIOMETRIC VERIFIED · WELCOME, BOSS', 'BIOMETRIC')");
                    }
                }
            }
        };
        IntentFilter filter = new IntentFilter();
        filter.addAction(Intent.ACTION_SCREEN_OFF);
        filter.addAction(Intent.ACTION_SCREEN_ON);
        filter.addAction(Intent.ACTION_USER_PRESENT);
        registerReceiver(powerReceiver, filter);
    }

    private boolean hasEnrolledFingerprint() {
        try {
            FingerprintManager fm = (FingerprintManager) getSystemService(Context.FINGERPRINT_SERVICE);
            return fm != null && fm.isHardwareDetected() && fm.hasEnrolledFingerprints();
        } catch (Throwable t) {
            return false;
        }
    }

    private void stopFingerprintListening() {
        if (fpArmRunnable != null) {
            mainHandler.removeCallbacks(fpArmRunnable);
            fpArmRunnable = null;
        }
        fpListening = false;
        CancellationSignal cs = fpCancelSignal;
        fpCancelSignal = null;
        if (cs != null) {
            try { cs.cancel(); } catch (Throwable ignored) {}
        }
    }

    private void startFingerprintListening() {
        mainHandler.post(new Runnable() {
            @Override
            public void run() {
                if (!inSleepHub || screenOffSleep || !bioLockEnabled || !hasEnrolledFingerprint()) {
                    stopFingerprintListening();
                    return;
                }
                if (fpListening && fpCancelSignal != null && !fpCancelSignal.isCanceled()) {
                    return;
                }
                if (fpArmRunnable != null) {
                    mainHandler.removeCallbacks(fpArmRunnable);
                }
                fpArmRunnable = new Runnable() {
                    @Override
                    public void run() {
                        fpArmRunnable = null;
                        armFingerprintNow();
                    }
                };
                mainHandler.postDelayed(fpArmRunnable, 120L);
            }
        });
    }

    private void armFingerprintNow() {
        if (!activityVisible || !inSleepHub || screenOffSleep || !bioLockEnabled || !hasEnrolledFingerprint()) {
            stopFingerprintListening();
            return;
        }
        if (fpListening && fpCancelSignal != null && !fpCancelSignal.isCanceled()) {
            return;
        }
        try {
            FingerprintManager fm = (FingerprintManager) getSystemService(Context.FINGERPRINT_SERVICE);
            if (fm == null) return;
            fpCancelSignal = new CancellationSignal();
            fpListening = true;
            fm.authenticate(null, fpCancelSignal, 0, new FingerprintManager.AuthenticationCallback() {
                @Override
                public void onAuthenticationSucceeded(FingerprintManager.AuthenticationResult result) {
                    fpCancelSignal = null;
                    fpListening = false;
                    fpRetryCount = 0;
                    inSleepHub = false;
                    screenOffSleep = false;
                    setKeepScreenOn(true);
                    setSleepHubBrightness(false);
                    pulseHapticPattern(new long[]{0, 16, 48, 28});
                    try {
                        KeyguardManager km = (KeyguardManager) getSystemService(Context.KEYGUARD_SERVICE);
                        if (km != null && Build.VERSION.SDK_INT >= 26 && km.isKeyguardLocked()) {
                            km.requestDismissKeyguard(MainActivity.this, null);
                        }
                    } catch (Exception ignored) {}
                    evalJs("window.onFridayBioUnlock && window.onFridayBioUnlock('BIOMETRIC VERIFIED · WELCOME, BOSS', 'BIOMETRIC')");
                }

                @Override
                public void onAuthenticationHelp(int helpCode, CharSequence helpString) {
                    pulseHaptic(14);
                    String msg = (helpString != null && helpString.length() > 0)
                            ? helpString.toString().toUpperCase()
                            : "HOLD STEADY ON REAR SENSOR";
                    evalJs("window.onFridayBioStatus && window.onFridayBioStatus('help', " + JSONObject.quote(msg) + ")");
                }

                @Override
                public void onAuthenticationFailed() {
                    pulseHapticPattern(new long[]{0, 42, 36, 42, 36, 65});
                    evalJs("window.onFridayBioStatus && window.onFridayBioStatus('err', 'ACCESS DENIED · UNAUTHORIZED PRINT')");
                }

                @Override
                public void onAuthenticationError(int errorCode, CharSequence errString) {
                    fpListening = false;
                    fpCancelSignal = null;
                    if (errorCode == FingerprintManager.FINGERPRINT_ERROR_CANCELED
                            || errorCode == FingerprintManager.FINGERPRINT_ERROR_USER_CANCELED) {
                        // Retry cleanly once if systemui briefly interrupted during power-button handoff
                        if (inSleepHub && !screenOffSleep && bioLockEnabled && fpRetryCount < 3) {
                            fpRetryCount++;
                            mainHandler.postDelayed(new Runnable() {
                                @Override
                                public void run() { startFingerprintListening(); }
                            }, 350L);
                        }
                        return;
                    }
                    if (errorCode == FingerprintManager.FINGERPRINT_ERROR_LOCKOUT
                            || errorCode == FingerprintManager.FINGERPRINT_ERROR_LOCKOUT_PERMANENT) {
                        pulseHapticPattern(new long[]{0, 70, 50, 70});
                        evalJs("window.onFridayBioStatus && window.onFridayBioStatus('lockout', 'SENSOR LOCKED · USE PIN FALLBACK')");
                        return;
                    }
                    evalJs("window.onFridayBioStatus && window.onFridayBioStatus('err', " + JSONObject.quote(String.valueOf(errString).toUpperCase()) + ")");
                }
            }, mainHandler);
            evalJs("window.onFridayBioStatus && window.onFridayBioStatus('armed', 'BIOMETRIC LOCK · TOUCH REAR SENSOR')");
        } catch (Throwable ignored) {
            fpListening = false;
            fpCancelSignal = null;
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQ_PIN_UNLOCK && resultCode == RESULT_OK) {
            stopFingerprintListening();
            inSleepHub = false;
            screenOffSleep = false;
            setKeepScreenOn(true);
            setSleepHubBrightness(false);
            pulseHapticPattern(new long[]{0, 16, 48, 28});
            evalJs("window.onFridayBioUnlock && window.onFridayBioUnlock('CREDENTIAL VERIFIED · WELCOME, BOSS', 'PIN')");
        }
    }

    private void setKeepScreenOn(final boolean keepOn) {
        runOnUiThread(new Runnable() {
            @Override
            public void run() {
                try {
                    if (keepOn) {
                        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
                    } else {
                        getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
                    }
                } catch (Exception ignored) {}
            }
        });
    }

    private void wakeScreenImmediate() {
        try {
            PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
            if (pm != null) {
                PowerManager.WakeLock wl = pm.newWakeLock(
                        PowerManager.SCREEN_BRIGHT_WAKE_LOCK
                                | PowerManager.ACQUIRE_CAUSES_WAKEUP
                                | PowerManager.ON_AFTER_RELEASE,
                        "friday:sleephubwake"
                );
                wl.acquire(800L);
            }
        } catch (Exception ignored) {}
    }

    private void setSleepHubBrightness(final boolean dim) {
        runOnUiThread(new Runnable() {
            @Override
            public void run() {
                try {
                    WindowManager.LayoutParams lp = getWindow().getAttributes();
                    lp.screenBrightness = dim ? 0.18f : WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE;
                    getWindow().setAttributes(lp);
                } catch (Exception ignored) {}
            }
        });
    }

    private void pulseHaptic(int ms) {
        try {
            Vibrator v = (Vibrator) getSystemService(Context.VIBRATOR_SERVICE);
            if (v != null) {
                if (Build.VERSION.SDK_INT >= 26) {
                    v.vibrate(VibrationEffect.createOneShot(ms, VibrationEffect.DEFAULT_AMPLITUDE));
                } else {
                    v.vibrate(ms);
                }
            }
        } catch (Exception ignored) {}
    }

    private void pulseHapticPattern(long[] timings) {
        try {
            Vibrator v = (Vibrator) getSystemService(Context.VIBRATOR_SERVICE);
            if (v != null) {
                if (Build.VERSION.SDK_INT >= 26) {
                    v.vibrate(VibrationEffect.createWaveform(timings, -1));
                } else {
                    v.vibrate(timings, -1);
                }
            }
        } catch (Exception ignored) {}
    }

    private class FridayBridge {
        @JavascriptInterface
        public String getBatteryInfo() {
            try {
                Intent bi = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
                int level = bi != null ? bi.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) : -1;
                int scale = bi != null ? bi.getIntExtra(BatteryManager.EXTRA_SCALE, 100) : 100;
                int status = bi != null ? bi.getIntExtra(BatteryManager.EXTRA_STATUS, -1) : -1;
                int plugged = bi != null ? bi.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) : 0;
                int pct = (level >= 0 && scale > 0) ? Math.round(level * 100f / scale) : 0;
                boolean charging = plugged != 0
                        || status == BatteryManager.BATTERY_STATUS_CHARGING
                        || status == BatteryManager.BATTERY_STATUS_FULL;
                JSONObject obj = new JSONObject();
                obj.put("pct", pct);
                obj.put("charging", charging);
                return obj.toString();
            } catch (Exception e) {
                return "{\"pct\":0,\"charging\":false}";
            }
        }

        @JavascriptInterface
        public String getStorageInfo() {
            try {
                StatFs stat = new StatFs(Environment.getDataDirectory().getPath());
                long total = stat.getTotalBytes();
                long avail = stat.getAvailableBytes();
                long used = Math.max(0L, total - avail);
                double totalGb = total / (1024.0 * 1024.0 * 1024.0);
                double usedGb = used / (1024.0 * 1024.0 * 1024.0);
                double freeGb = avail / (1024.0 * 1024.0 * 1024.0);
                int pct = total > 0 ? (int) Math.round(used * 100.0 / total) : 0;
                JSONObject obj = new JSONObject();
                obj.put("used_gb", Math.round(usedGb * 10.0) / 10.0);
                obj.put("free_gb", Math.round(freeGb * 10.0) / 10.0);
                obj.put("total_gb", Math.round(totalGb * 10.0) / 10.0);
                obj.put("pct", pct);
                return obj.toString();
            } catch (Exception e) {
                return "{\"used_gb\":0,\"free_gb\":0,\"total_gb\":0,\"pct\":0}";
            }
        }

        @JavascriptInterface
        public void openExternalUrl(final String url) {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    try {
                        Intent i = new Intent(Intent.ACTION_VIEW, Uri.parse(url));
                        startActivity(i);
                    } catch (Exception ignored) {}
                }
            });
        }

        @JavascriptInterface
        public void playAudioWithFollowup(final String audioUrl, final boolean listenNext) {
            playAudioInternal(audioUrl, listenNext);
        }

        @JavascriptInterface
        public boolean hasFingerprint() {
            return hasEnrolledFingerprint();
        }

        @JavascriptInterface
        public void setBioLockEnabled(boolean enabled) {
            bioLockEnabled = enabled;
            if (inSleepHub && enabled) {
                startFingerprintListening();
            } else if (!enabled) {
                stopFingerprintListening();
            }
        }

        @JavascriptInterface
        public void unlockWithDevicePin() {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    try {
                        KeyguardManager km = (KeyguardManager) getSystemService(Context.KEYGUARD_SERVICE);
                        if (km != null) {
                            Intent i = km.createConfirmDeviceCredentialIntent(
                                    "FRIDAY // STARK SECURITY",
                                    "Verify PIN or Pattern to unlock HUD"
                            );
                            if (i != null) {
                                startActivityForResult(i, REQ_PIN_UNLOCK);
                                return;
                            }
                        }
                    } catch (Exception ignored) {}
                    stopFingerprintListening();
                    inSleepHub = false;
                    screenOffSleep = false;
                    setSleepHubBrightness(false);
                    evalJs("window.onFridayBioUnlock && window.onFridayBioUnlock('UNLOCKED')");
                }
            });
        }

        @JavascriptInterface
        public void onSleepHubState(boolean active) {
            inSleepHub = active;
            if (active) {
                enteredSleepHubAtMs = System.currentTimeMillis();
                screenOffSleep = false;
                setKeepScreenOn(true);
                startFingerprintListening();
            } else {
                stopFingerprintListening();
                screenOffSleep = false;
                setKeepScreenOn(true);
            }
            setSleepHubBrightness(active);
        }

        @JavascriptInterface
        public void vibrate(int ms) {
            pulseHaptic(ms);
        }

        @JavascriptInterface
        public boolean isWakeEnabled() {
            return wakeEnabled;
        }

        @JavascriptInterface
        public void setWakeEnabled(boolean enabled) {
            wakeEnabled = enabled;
        }

        @JavascriptInterface
        public boolean isAiSleeping() {
            return aiSleeping;
        }

        @JavascriptInterface
        public void setAiSleeping(boolean sleeping) {
            aiSleeping = sleeping;
            if (sleeping) {
                inConversation = false;
                directListenRequested = false;
                abortWakeCapture = true;
                stopCurrentCapture = true;
                followUpAfterAudio = false;
                HttpURLConnection wc = activeWakeConn;
                if (wc != null) {
                    try { wc.disconnect(); } catch (Exception ignored) {}
                }
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() { releasePlayer(); }
                });
            }
        }

        @JavascriptInterface
        public void endConversation() {
            inConversation = false;
            followUpAfterAudio = false;
            directListenRequested = false;
            stopCurrentCapture = true;
            runOnUiThread(new Runnable() {
                @Override
                public void run() { releasePlayer(); }
            });
        }

        @JavascriptInterface
        public void interruptAndListen() {
            if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, 101);
                return;
            }
            aiSleeping = false;
            followUpAfterAudio = false;
            isPlayingTts = false;
            muteMicUntilMs = 0L;
            stopCurrentCapture = false;
            abortWakeCapture = true;
            directListenRequested = true;
            HttpURLConnection wc = activeWakeConn;
            if (wc != null) {
                try { wc.disconnect(); } catch (Exception ignored) {}
            }
            runOnUiThread(new Runnable() {
                @Override
                public void run() { releasePlayerKeepFlags(); }
            });
        }

        @JavascriptInterface
        public void openSettings() {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    try { startActivity(new Intent(Settings.ACTION_SETTINGS)); } catch (Exception ignored) {}
                }
            });
        }

        @JavascriptInterface
        public void openTailscale() {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    try {
                        Intent i = getPackageManager().getLaunchIntentForPackage("com.tailscale.ipn");
                        if (i != null) startActivity(i);
                    } catch (Exception ignored) {}
                }
            });
        }

        @JavascriptInterface
        public void stopAudio() {
            inConversation = false;
            followUpAfterAudio = false;
            runOnUiThread(new Runnable() {
                @Override
                public void run() { releasePlayer(); }
            });
        }

        @JavascriptInterface
        public void playAudio(final String audioUrl) {
            playAudioInternal(audioUrl, false);
        }

        @JavascriptInterface
        public void stopRecording() {
            stopCurrentCapture = true;
        }

        @JavascriptInterface
        public void startRecording(final String uploadUrl) {
            if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, 101);
                evalJs("window.onFridayVoiceError && window.onFridayVoiceError('Grant Mic permission and tap again')");
                return;
            }
            aiSleeping = false;
            stopCurrentCapture = false;
            abortWakeCapture = true;
            directListenRequested = true;
            HttpURLConnection wc = activeWakeConn;
            if (wc != null) {
                try { wc.disconnect(); } catch (Exception ignored) {}
            }
        }

        @JavascriptInterface
        public void capturePhoto(final String uploadUrl) {
            if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(new String[]{Manifest.permission.CAMERA}, 101);
                evalJs("window.onFridayVisionError && window.onFridayVisionError('Grant Camera permission and tap again')");
                return;
            }
            pendingVisionUrl = uploadUrl;
            runOnUiThread(new Runnable() {
                @Override
                public void run() { openCameraOverlay(); }
            });
        }

        @JavascriptInterface
        public void startLiveVision(final String target) {
            if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(new String[]{Manifest.permission.CAMERA}, 101);
                evalJs("window.onFridayVisionError && window.onFridayVisionError('Grant Camera permission and tap again')");
                return;
            }
            runOnUiThread(new Runnable() {
                @Override
                public void run() { openLiveVisionOverlay(target != null ? target.trim() : ""); }
            });
        }
    }

    private void playAudioInternal(final String audioUrl, final boolean listenAfterFinish) {
        isPlayingTts = true;
        followUpAfterAudio = listenAfterFinish;
        inConversation = listenAfterFinish;
        runOnUiThread(new Runnable() {
            @Override
            public void run() {
                releasePlayerKeepFlags();
                try {
                    mediaPlayer = new MediaPlayer();
                    mediaPlayer.setAudioAttributes(new AudioAttributes.Builder()
                            .setUsage(AudioAttributes.USAGE_MEDIA)
                            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                            .build());
                    mediaPlayer.setDataSource(audioUrl);
                    mediaPlayer.setOnPreparedListener(new MediaPlayer.OnPreparedListener() {
                        @Override
                        public void onPrepared(MediaPlayer mp) { mp.start(); }
                    });
                    mediaPlayer.setOnCompletionListener(new MediaPlayer.OnCompletionListener() {
                        @Override
                        public void onCompletion(MediaPlayer mp) {
                            boolean doFollow = followUpAfterAudio && !aiSleeping;
                            releasePlayer();
                            if (doFollow) {
                                muteMicUntilMs = System.currentTimeMillis() + 340L;
                                directListenRequested = true;
                            } else {
                                inConversation = false;
                                evalJs("window.onFridayAudioDone && window.onFridayAudioDone()");
                            }
                        }
                    });
                    mediaPlayer.setOnErrorListener(new MediaPlayer.OnErrorListener() {
                        @Override
                        public boolean onError(MediaPlayer mp, int w, int e) {
                            boolean doFollow = followUpAfterAudio;
                            releasePlayer();
                            if (doFollow) {
                                directListenRequested = true;
                            } else {
                                evalJs("window.onFridayAudioDone && window.onFridayAudioDone()");
                            }
                            return true;
                        }
                    });
                    mediaPlayer.prepareAsync();
                } catch (Exception e) {
                    releasePlayer();
                    evalJs("window.onFridayAudioDone && window.onFridayAudioDone()");
                }
            }
        });
    }

    private void startAlwaysOnAudioLoop() {
        if (audioLoopThread != null) return;
        audioLoopThread = new Thread(new Runnable() {
            @Override
            public void run() {
                runContinuousMicLoop();
            }
        }, "FridayWakeLoop");
        audioLoopThread.setDaemon(true);
        audioLoopThread.start();
    }

    private void runContinuousMicLoop() {
        // 800ms circular pre-roll buffer (8 chunks x 1600 samples @ 16kHz = 25,600 bytes)
        final int CHUNK_SAMPLES = 1600; // 100ms
        final int PREROLL_CHUNKS = 8;
        byte[][] preRoll = new byte[PREROLL_CHUNKS][CHUNK_SAMPLES * 2];
        int preRollIdx = 0;
        int preRollFilled = 0;

        AudioRecord rec = null;
        AcousticEchoCanceler aec = null;
        AutomaticGainControl agc = null;
        NoiseSuppressor ns = null;
        short[] chunk = new short[CHUNK_SAMPLES];
        double noiseFloor = 260.0;
        double ttsEchoFloor = 1000.0;
        int consecutiveLoud = 0;
        int bargeInFrames = 0;

        while (appAlive) {
            try {
                boolean hasPerm = checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED;
                boolean shouldListen = !aiSleeping && (activityVisible || inSleepHub) && hasPerm && camOverlay == null && (wakeEnabled || directListenRequested || isPlayingTts);

                if (!shouldListen) {
                    if (aec != null) { try { aec.release(); } catch (Throwable ignored) {} aec = null; }
                    if (agc != null) { try { agc.release(); } catch (Throwable ignored) {} agc = null; }
                    if (ns != null) { try { ns.release(); } catch (Throwable ignored) {} ns = null; }
                    if (rec != null) {
                        try { rec.stop(); } catch (Exception ignored) {}
                        try { rec.release(); } catch (Exception ignored) {}
                        rec = null;
                    }
                    preRollFilled = 0;
                    consecutiveLoud = 0;
                    bargeInFrames = 0;
                    Thread.sleep(220);
                    continue;
                }

                if (rec == null) {
                    int minBuf = AudioRecord.getMinBufferSize(
                            SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
                    // 1.0s kernel ring buffer (32,000 bytes) so zero samples drop during fast GPU HTTP checks
                    int bufSize = Math.max(minBuf * 4, 32000);
                    // Use MIC first on Galaxy J6 for full bottom-mic hardware preamp gain; fallback to VOICE_RECOGNITION
                    rec = new AudioRecord(
                            MediaRecorder.AudioSource.MIC,
                            SAMPLE_RATE,
                            AudioFormat.CHANNEL_IN_MONO,
                            AudioFormat.ENCODING_PCM_16BIT,
                            bufSize
                    );
                    if (rec.getState() != AudioRecord.STATE_INITIALIZED) {
                        try { rec.release(); } catch (Exception ignored) {}
                        rec = new AudioRecord(
                                MediaRecorder.AudioSource.VOICE_RECOGNITION,
                                SAMPLE_RATE,
                                AudioFormat.CHANNEL_IN_MONO,
                                AudioFormat.ENCODING_PCM_16BIT,
                                bufSize
                        );
                    }
                    if (rec.getState() != AudioRecord.STATE_INITIALIZED) {
                        try { rec.release(); } catch (Exception ignored) {}
                        rec = null;
                        Thread.sleep(800);
                        continue;
                    }
                    try {
                        int sid = rec.getAudioSessionId();
                        if (AcousticEchoCanceler.isAvailable()) {
                            aec = AcousticEchoCanceler.create(sid);
                            if (aec != null) aec.setEnabled(true);
                        }
                        if (AutomaticGainControl.isAvailable()) {
                            agc = AutomaticGainControl.create(sid);
                            if (agc != null) agc.setEnabled(true);
                        }
                        if (NoiseSuppressor.isAvailable()) {
                            ns = NoiseSuppressor.create(sid);
                            if (ns != null) ns.setEnabled(true);
                        }
                    } catch (Throwable ignored) {}
                    rec.startRecording();
                    preRollFilled = 0;
                    consecutiveLoud = 0;
                    bargeInFrames = 0;
                }

                // While FRIDAY is speaking: monitor for loud user voice barge-in (interrupt while speaking!)
                if ((isPlayingTts || System.currentTimeMillis() < muteMicUntilMs) && !directListenRequested) {
                    int nr = rec.read(chunk, 0, CHUNK_SAMPLES);
                    if (nr > 0 && isPlayingTts && wakeEnabled && !aiSleeping) {
                        long sq = 0;
                        byte[] fb = preRoll[preRollIdx];
                        for (int i = 0; i < nr; i++) {
                            short s = chunk[i];
                            sq += (long) s * (long) s;
                            fb[i * 2] = (byte) (s & 0xFF);
                            fb[i * 2 + 1] = (byte) ((s >> 8) & 0xFF);
                        }
                        preRollIdx = (preRollIdx + 1) % PREROLL_CHUNKS;
                        if (preRollFilled < PREROLL_CHUNKS) preRollFilled++;

                        double speakRms = Math.sqrt(sq / (double) nr);
                        double bargeThresh = Math.max(3600.0, ttsEchoFloor * 2.45);
                        if (speakRms > bargeThresh) {
                            bargeInFrames++;
                            if (bargeInFrames >= 3) {
                                // User spoke clearly over FRIDAY -> cut TTS immediately and listen!
                                bargeInFrames = 0;
                                followUpAfterAudio = false;
                                isPlayingTts = false;
                                muteMicUntilMs = 0L;
                                runOnUiThread(new Runnable() {
                                    @Override
                                    public void run() { releasePlayerKeepFlags(); }
                                });
                                pulseHaptic(22);
                                evalJs("window.onFridayInterrupted && window.onFridayInterrupted()");
                                directListenRequested = true;
                                continue;
                            }
                        } else {
                            bargeInFrames = 0;
                            ttsEchoFloor = Math.max(650.0, Math.min(3400.0, ttsEchoFloor * 0.90 + speakRms * 0.10));
                        }
                    } else {
                        preRollFilled = 0;
                        bargeInFrames = 0;
                    }
                    consecutiveLoud = 0;
                    evalJs("window.onFridayMicLevel && window.onFridayMicLevel(0)");
                    continue;
                }

                // Direct command capture (via Orb tap, interrupt, or right after "Yes, Boss?")
                if (directListenRequested) {
                    directListenRequested = false;
                    abortWakeCapture = false;
                    stopCurrentCapture = false;
                    bargeInFrames = 0;
                    pulseHaptic(14);
                    evalJs("window.onFridayDirectListenStart && window.onFridayDirectListenStart()");
                    int directPre = Math.min(preRollFilled, 4);
                    captureAndUploadUtterance(rec, chunk, preRoll, preRollIdx, directPre, false, noiseFloor);
                    preRollFilled = 0;
                    consecutiveLoud = 0;
                    continue;
                }

                int n = rec.read(chunk, 0, CHUNK_SAMPLES);
                if (n <= 0) continue;

                long sumSq = 0;
                byte[] frameBytes = preRoll[preRollIdx];
                for (int i = 0; i < n; i++) {
                    short s = chunk[i];
                    sumSq += (long) s * (long) s;
                    frameBytes[i * 2] = (byte) (s & 0xFF);
                    frameBytes[i * 2 + 1] = (byte) ((s >> 8) & 0xFF);
                }
                preRollIdx = (preRollIdx + 1) % PREROLL_CHUNKS;
                if (preRollFilled < PREROLL_CHUNKS) preRollFilled++;

                double rms = Math.sqrt(sumSq / (double) n);
                double norm = Math.min(1.0, rms / 3200.0);
                evalJs("window.onFridayMicLevel && window.onFridayMicLevel(" + String.format("%.2f", norm) + ")");

                double triggerThresh = Math.max(380.0, Math.min(1300.0, noiseFloor * 2.15));
                if (rms > triggerThresh) {
                    consecutiveLoud++;
                } else {
                    consecutiveLoud = 0;
                    noiseFloor = Math.max(130.0, Math.min(950.0, noiseFloor * 0.95 + rms * 0.05));
                    learnedAmbientRms = noiseFloor;
                }

                // 3 consecutive 100ms speech frames -> capture candidate wake utterance with 800ms pre-roll!
                if (wakeEnabled && !aiSleeping && consecutiveLoud >= 3) {
                    abortWakeCapture = false;
                    stopCurrentCapture = false;
                    evalJs("window.onFridayWakeCandidate && window.onFridayWakeCandidate()");
                    byte[] carryOver = captureAndUploadUtterance(rec, chunk, preRoll, preRollIdx, preRollFilled, true, noiseFloor);
                    noiseFloor = learnedAmbientRms;
                    preRollFilled = 0;
                    consecutiveLoud = 0;
                    // Carry overlap tail (from continuous room audio or Orb-tap preemption) into preRoll so "Fri-day" never splits!
                    if (carryOver != null && carryOver.length >= CHUNK_SAMPLES * 2) {
                        int chunkBytes = CHUNK_SAMPLES * 2;
                        int chunksToCopy = Math.min(6, carryOver.length / chunkBytes);
                        int startByte = carryOver.length - (chunksToCopy * chunkBytes);
                        preRollIdx = 0;
                        for (int c = 0; c < chunksToCopy; c++) {
                            System.arraycopy(carryOver, startByte + c * chunkBytes, preRoll[c], 0, chunkBytes);
                        }
                        preRollIdx = chunksToCopy % PREROLL_CHUNKS;
                        preRollFilled = chunksToCopy;
                    }
                }
            } catch (Exception e) {
                if (aec != null) { try { aec.release(); } catch (Throwable ignored) {} aec = null; }
                if (agc != null) { try { agc.release(); } catch (Throwable ignored) {} agc = null; }
                if (ns != null) { try { ns.release(); } catch (Throwable ignored) {} ns = null; }
                if (rec != null) {
                    try { rec.release(); } catch (Exception ignored) {}
                    rec = null;
                }
                try { Thread.sleep(500); } catch (Exception ignored) {}
            }
        }

        if (aec != null) { try { aec.release(); } catch (Throwable ignored) {} }
        if (agc != null) { try { agc.release(); } catch (Throwable ignored) {} }
        if (ns != null) { try { ns.release(); } catch (Throwable ignored) {} }
        if (rec != null) {
            try { rec.stop(); } catch (Exception ignored) {}
            try { rec.release(); } catch (Exception ignored) {}
        }
    }

    private byte[] captureAndUploadUtterance(
            AudioRecord rec,
            short[] chunk,
            byte[][] preRoll,
            int preRollIdx,
            int preRollFilled,
            boolean wakeMode,
            double baseNoise
    ) {
        try {
            ByteArrayOutputStream pcm = new ByteArrayOutputStream();
            if (preRoll != null && preRollFilled > 0) {
                int start = (preRollIdx - preRollFilled + preRoll.length) % preRoll.length;
                for (int k = 0; k < preRollFilled; k++) {
                    byte[] b = preRoll[(start + k) % preRoll.length];
                    pcm.write(b, 0, b.length);
                }
            }

            long startMs = System.currentTimeMillis();
            long speechLastMs = startMs;
            boolean heardSpeech = wakeMode; // wakeMode already triggered on speech
            boolean hitMaxWindow = false;
            double maxRms = 0.0;
            double sumRms = 0.0;
            int rmsFrames = 0;
            // Rolling 2.6s max wake window so continuous background TV/video never delays "Friday" wake!
            long maxTotalMs = wakeMode ? 2600L : 15000L;

            while (appAlive && !stopCurrentCapture && !isPlayingTts) {
                if (wakeMode && (abortWakeCapture || directListenRequested)) {
                    return pcm.toByteArray();
                }
                if (!wakeMode && directListenRequested) {
                    directListenRequested = false;
                }
                int n = rec.read(chunk, 0, chunk.length);
                if (n <= 0) break;

                long sumSq = 0;
                for (int i = 0; i < n; i++) {
                    short s = chunk[i];
                    sumSq += (long) s * (long) s;
                    pcm.write(s & 0xFF);
                    pcm.write((s >> 8) & 0xFF);
                }
                double rms = Math.sqrt(sumSq / (double) n);
                if (rms > maxRms) maxRms = rms;
                sumRms += rms;
                rmsFrames++;
                double norm = Math.min(1.0, rms / 3200.0);
                evalJs("window.onFridayMicLevel && window.onFridayMicLevel(" + String.format("%.2f", norm) + ")");

                // Dynamic speech keep threshold adapts to user's voice peak so background TV doesn't hold mic open for 15s!
                double dynamicFloor = Math.max(200.0, Math.min(820.0, baseNoise * 1.45));
                double speechKeepThresh = (!wakeMode && maxRms > dynamicFloor * 1.8)
                        ? Math.max(dynamicFloor, Math.min(1450.0, maxRms * 0.28))
                        : dynamicFloor;

                long now = System.currentTimeMillis();
                if (rms > speechKeepThresh) {
                    heardSpeech = true;
                    speechLastMs = now;
                }

                // Direct mode: wait up to 8s if completely silent; if quiet speech occurred, send after pause
                if (!wakeMode && !heardSpeech) {
                    if (maxRms > 135.0 && (now - startMs) > 2400L) {
                        break;
                    }
                    if ((now - startMs) > 7500L) {
                        if (maxRms > 95.0) break;
                        if (inConversation) {
                            inConversation = false;
                            evalJs("window.onFridayConvEnded && window.onFridayConvEnded()");
                        } else {
                            evalJs("window.onFridayVoiceError && window.onFridayVoiceError('No speech heard — tap orb and speak')");
                        }
                        return null;
                    }
                }

                long spokenSpan = speechLastMs - startMs;
                long silenceCutoffMs = wakeMode
                        ? (spokenSpan <= 1400L ? 680L : 1250L)
                        : 1450L;

                if (heardSpeech && (now - speechLastMs) > silenceCutoffMs) {
                    break;
                }
                if ((now - startMs) > maxTotalMs) {
                    hitMaxWindow = true;
                    break;
                }
            }

            if (isPlayingTts) {
                return null;
            }
            if (wakeMode && (abortWakeCapture || directListenRequested)) {
                return pcm.toByteArray();
            }

            byte[] pcmBytes = pcm.toByteArray();
            int minBytes = wakeMode ? 12800 : 8000; // ~0.40s for wake, ~0.25s for direct tap
            if (pcmBytes.length < minBytes) {
                if (!wakeMode) {
                    evalJs("window.onFridayVoiceError && window.onFridayVoiceError('Recording too short — speak right after tapping')");
                } else {
                    evalJs("window.onFridayWakeIgnored && window.onFridayWakeIgnored()");
                }
                return null;
            }

            if (!wakeMode) {
                evalJs("window.onFridayAutoStop && window.onFridayAutoStop()");
            } else {
                evalJs("window.onFridayWakeChecking && window.onFridayWakeChecking()");
            }

            byte[] wav = wrapWav(pcmBytes, SAMPLE_RATE, 1, 16);
            String targetUrl = FRIDAY_URL + "api/voice?wake_mode=" + (wakeMode ? "1" : "0");
            HttpURLConnection conn = (HttpURLConnection) new URL(targetUrl).openConnection();
            if (wakeMode) activeWakeConn = conn;
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setConnectTimeout(8000);
            conn.setReadTimeout(120000);
            conn.setRequestProperty("Content-Type", "audio/wav");
            conn.setFixedLengthStreamingMode(wav.length);
            OutputStream os = conn.getOutputStream();
            os.write(wav);
            os.flush();
            os.close();

            int code = conn.getResponseCode();
            InputStream is = (code >= 200 && code < 400) ? conn.getInputStream() : conn.getErrorStream();
            ByteArrayOutputStream resp = new ByteArrayOutputStream();
            byte[] rb = new byte[4096];
            int rn;
            while (is != null && (rn = is.read(rb)) != -1) resp.write(rb, 0, rn);
            if (wakeMode) activeWakeConn = null;

            // If user tapped Orb while wake HTTP was in flight, discard wake response cleanly!
            if (wakeMode && (abortWakeCapture || directListenRequested)) {
                return null;
            }

            String jsonStr = resp.toString("UTF-8");
            JSONObject parsed = new JSONObject(jsonStr);
            if (parsed.optBoolean("ignored", false)) {
                if (rmsFrames > 0) {
                    double avgRms = sumRms / rmsFrames;
                    learnedAmbientRms = Math.max(120.0, Math.min(850.0, baseNoise * 0.80 + avgRms * 0.20));
                }
                evalJs("window.onFridayWakeIgnored && window.onFridayWakeIgnored()");
                // If continuous room audio hit the 2.6s window cap, keep 600ms overlap so "Fri-day" across boundary isn't split!
                return hitMaxWindow ? pcmBytes : null;
            }

            if (parsed.optBoolean("wake_only", false)) {
                pulseHaptic(20);
                String ackUrl = parsed.optString("audio_url", "");
                evalJs("window.onFridayWakeAck && window.onFridayWakeAck(" + JSONObject.quote(jsonStr) + ")");
                if (ackUrl != null && !ackUrl.isEmpty()) {
                    String fullUrl = ackUrl.startsWith("http") ? ackUrl : (FRIDAY_URL.replaceAll("/$", "") + ackUrl);
                    playAudioInternal(fullUrl, true);
                } else {
                    directListenRequested = true;
                }
                return null;
            }

            if (wakeMode) {
                pulseHaptic(18);
            }
            evalJs("window.onFridayVoiceResult && window.onFridayVoiceResult(" + JSONObject.quote(jsonStr) + ")");
            return null;
        } catch (Exception e) {
            activeWakeConn = null;
            if (wakeMode && (abortWakeCapture || directListenRequested)) {
                return null;
            }
            if (!wakeMode) {
                evalJs("window.onFridayVoiceError && window.onFridayVoiceError(" + JSONObject.quote("Voice error: " + e.getMessage()) + ")");
            } else {
                evalJs("window.onFridayWakeIgnored && window.onFridayWakeIgnored()");
            }
            return null;
        }
    }

    private void openCameraOverlay() {
        closeCameraOverlay();
        camOverlay = new FrameLayout(this);
        camOverlay.setBackgroundColor(Color.BLACK);

        SurfaceView sv = new SurfaceView(this);
        camOverlay.addView(sv, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT));

        TextView hud = new TextView(this);
        hud.setText("FRIDAY // OPTICAL SENSOR");
        hud.setTextColor(0xFF00E5FF);
        hud.setTextSize(13);
        hud.setGravity(Gravity.CENTER);
        hud.setBackgroundColor(0x88000000);
        hud.setPadding(16, 28, 16, 20);
        camOverlay.addView(hud, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.WRAP_CONTENT, Gravity.TOP));

        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.HORIZONTAL);
        bar.setGravity(Gravity.CENTER);
        bar.setBackgroundColor(0xAA000000);
        bar.setPadding(24, 28, 24, 38);

        Button cancelBtn = makeHudButton("CANCEL", 0xFFFF3358);
        cancelBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                closeCameraOverlay();
                evalJs("window.onFridayVisionError && window.onFridayVisionError('Capture cancelled')");
            }
        });

        final Button snapBtn = makeHudButton("CAPTURE", 0xFF00E5FF);
        snapBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                snapBtn.setEnabled(false);
                snapBtn.setText("CAPTURING...");
                takeCameraPicture();
            }
        });

        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f);
        lp.setMargins(12, 0, 12, 0);
        bar.addView(cancelBtn, lp);
        bar.addView(snapBtn, lp);

        camOverlay.addView(bar, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM));

        rootLayout.addView(camOverlay, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT));

        sv.getHolder().addCallback(new SurfaceHolder.Callback() {
            @Override
            public void surfaceCreated(SurfaceHolder holder) {
                try {
                    camera = Camera.open(0);
                    camera.setDisplayOrientation(90);
                    Camera.Parameters params = camera.getParameters();
                    List<String> modes = params.getSupportedFocusModes();
                    if (modes != null && modes.contains(Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE)) {
                        params.setFocusMode(Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE);
                    }
                    params.setJpegQuality(85);
                    camera.setParameters(params);
                    camera.setPreviewDisplay(holder);
                    camera.startPreview();
                } catch (Exception e) {
                    closeCameraOverlay();
                    evalJs("window.onFridayVisionError && window.onFridayVisionError(" + JSONObject.quote("Camera error: " + e.getMessage()) + ")");
                }
            }
            @Override public void surfaceChanged(SurfaceHolder h, int f, int w, int ht) {}
            @Override public void surfaceDestroyed(SurfaceHolder h) { releaseCamera(); }
        });
    }

    private Button makeHudButton(String text, int color) {
        Button b = new Button(this);
        b.setText(text);
        b.setTextColor(color);
        b.setTextSize(13);
        GradientDrawable gd = new GradientDrawable();
        gd.setColor(0xCC041420);
        gd.setCornerRadius(999);
        gd.setStroke(3, color);
        b.setBackground(gd);
        b.setPadding(24, 24, 24, 24);
        return b;
    }

    private void takeCameraPicture() {
        if (camera == null) {
            closeCameraOverlay();
            evalJs("window.onFridayVisionError && window.onFridayVisionError('Camera not ready')");
            return;
        }
        try {
            camera.takePicture(null, null, new Camera.PictureCallback() {
                @Override
                public void onPictureTaken(final byte[] rawJpeg, Camera cam) {
                    final String targetUrl = pendingVisionUrl;
                    closeCameraOverlay();
                    new Thread(new Runnable() {
                        @Override
                        public void run() { processAndUploadPhoto(rawJpeg, targetUrl); }
                    }).start();
                }
            });
        } catch (Exception e) {
            closeCameraOverlay();
            evalJs("window.onFridayVisionError && window.onFridayVisionError(" + JSONObject.quote("Snap failed: " + e.getMessage()) + ")");
        }
    }

    private void processAndUploadPhoto(byte[] rawJpeg, String uploadUrl) {
        try {
            Bitmap bmp = BitmapFactory.decodeByteArray(rawJpeg, 0, rawJpeg.length);
            Matrix mx = new Matrix();
            mx.postRotate(90);
            int maxDim = 1024;
            float scale = Math.min(1f, (float) maxDim / Math.max(bmp.getWidth(), bmp.getHeight()));
            mx.postScale(scale, scale);
            Bitmap scaled = Bitmap.createBitmap(bmp, 0, 0, bmp.getWidth(), bmp.getHeight(), mx, true);
            bmp.recycle();

            ByteArrayOutputStream out = new ByteArrayOutputStream();
            scaled.compress(Bitmap.CompressFormat.JPEG, 82, out);
            scaled.recycle();
            byte[] jpeg = out.toByteArray();

            String previewUrl = "data:image/jpeg;base64," + Base64.encodeToString(jpeg, Base64.NO_WRAP);
            evalJs("window.onFridayPhotoPreview && window.onFridayPhotoPreview(" + JSONObject.quote(previewUrl) + ")");

            HttpURLConnection conn = (HttpURLConnection) new URL(uploadUrl).openConnection();
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setConnectTimeout(15000);
            conn.setReadTimeout(180000);
            conn.setRequestProperty("Content-Type", "image/jpeg");
            conn.setFixedLengthStreamingMode(jpeg.length);
            OutputStream os = conn.getOutputStream();
            os.write(jpeg);
            os.flush();
            os.close();

            int code = conn.getResponseCode();
            InputStream is = (code >= 200 && code < 400) ? conn.getInputStream() : conn.getErrorStream();
            ByteArrayOutputStream resp = new ByteArrayOutputStream();
            byte[] rb = new byte[4096];
            int rn;
            while (is != null && (rn = is.read(rb)) != -1) resp.write(rb, 0, rn);
            evalJs("window.onFridayVisionResult && window.onFridayVisionResult(" + JSONObject.quote(resp.toString("UTF-8")) + ")");
        } catch (Exception e) {
            evalJs("window.onFridayVisionError && window.onFridayVisionError(" + JSONObject.quote("Upload error: " + e.getMessage()) + ")");
        }
    }

    private static class LiveDetection {
        final String label;
        final String key;
        float x1, y1, x2, y2;      // currently displayed (smoothed)
        float tx1, ty1, tx2, ty2;  // latest detection target
        LiveDetection(String label, float x1, float y1, float x2, float y2) {
            this.label = label;
            this.key = label.replaceAll("\\s+\\d+%$", "");
            this.x1 = this.tx1 = x1; this.y1 = this.ty1 = y1;
            this.x2 = this.tx2 = x2; this.y2 = this.ty2 = y2;
        }
    }

    private class LiveHudOverlayView extends View {
        private final Paint boxPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Paint fillPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Paint tagBgPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Paint tagTextPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Paint retPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Paint scanPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private List<LiveDetection> detections = new ArrayList<>();
        private long lastUpdateMs = 0L;
        private float scanY = 0f;

        LiveHudOverlayView(Context ctx) {
            super(ctx);
            boxPaint.setStyle(Paint.Style.STROKE);
            boxPaint.setStrokeWidth(5f);
            fillPaint.setStyle(Paint.Style.FILL);
            tagBgPaint.setStyle(Paint.Style.FILL);
            tagBgPaint.setColor(0xCC021320);
            tagTextPaint.setColor(0xFFE6FAFF);
            tagTextPaint.setTextSize(28f);
            tagTextPaint.setTypeface(Typeface.create(Typeface.MONOSPACE, Typeface.BOLD));
            retPaint.setStyle(Paint.Style.STROKE);
            retPaint.setStrokeWidth(2.5f);
            retPaint.setColor(0x6600E5FF);
            scanPaint.setStyle(Paint.Style.STROKE);
            scanPaint.setStrokeWidth(3f);
            scanPaint.setColor(0x5500E5FF);
        }

        void updateDetections(List<LiveDetection> list) {
            // Match new boxes to existing ones (same label, nearest center) so they glide instead of jumping
            List<LiveDetection> prev = this.detections;
            for (LiveDetection n : list) {
                LiveDetection best = null;
                float bestD = 0.30f;
                for (LiveDetection p : prev) {
                    if (!p.key.equals(n.key)) continue;
                    float d = Math.abs((p.x1 + p.x2) - (n.tx1 + n.tx2)) * 0.5f
                            + Math.abs((p.y1 + p.y2) - (n.ty1 + n.ty2)) * 0.5f;
                    if (d < bestD) { bestD = d; best = p; }
                }
                if (best != null) {
                    n.x1 = best.x1; n.y1 = best.y1; n.x2 = best.x2; n.y2 = best.y2;
                }
            }
            this.detections = list;
            this.lastUpdateMs = System.currentTimeMillis();
            invalidate();
        }

        @Override
        protected void onDraw(Canvas canvas) {
            super.onDraw(canvas);
            int w = getWidth();
            int h = getHeight();
            if (w <= 0 || h <= 0) return;

            // Subtle animated Stark HUD radar scanline while actively scanning
            if (liveVisionActive && !liveVisionPaused) {
                float topBound = 118f;
                float botBound = Math.max(topBound + 100f, h - 220f);
                if (scanY < topBound || scanY > botBound) scanY = topBound;
                canvas.drawLine(28f, scanY, w - 28f, scanY, scanPaint);
                scanY += 6.5f;
                if (scanY > botBound) scanY = topBound;
                postInvalidateDelayed(33L); // Smooth 30fps HUD sweep with minimal CPU on J6
            }

            // Subtle Stark HUD corner viewfinder brackets
            float m = 28f, len = 42f;
            canvas.drawLine(m, 118f, m + len, 118f, retPaint);
            canvas.drawLine(m, 118f, m, 118f + len, retPaint);
            canvas.drawLine(w - m, 118f, w - m - len, 118f, retPaint);
            canvas.drawLine(w - m, 118f, w - m, 118f + len, retPaint);

            // Gently fade out stale boxes if no refresh for >5.5s
            long age = System.currentTimeMillis() - lastUpdateMs;
            float fade = (age < 5500L) ? 1.0f : Math.max(0.25f, 1.0f - (age - 5500L) / 3000f);
            int alphaByte = Math.max(40, Math.min(255, Math.round(255f * fade)));

            for (int i = 0; i < detections.size(); i++) {
                LiveDetection d = detections.get(i);
                // Smooth glide toward latest detection (~30fps lerp)
                d.x1 += (d.tx1 - d.x1) * 0.38f;
                d.y1 += (d.ty1 - d.y1) * 0.38f;
                d.x2 += (d.tx2 - d.x2) * 0.38f;
                d.y2 += (d.ty2 - d.y2) * 0.38f;
                int baseRgb = (i % 2 == 0) ? 0x00E5FF : 0xFFB300;
                int accent = (alphaByte << 24) | baseRgb;
                boxPaint.setColor(accent);
                fillPaint.setColor(((alphaByte / 10) << 24) | baseRgb);

                float l = d.x1 * w;
                float t = d.y1 * h;
                float r = d.x2 * w;
                float b = d.y2 * h;
                float bw = r - l;
                float bh = b - t;
                if (bw < 18f || bh < 18f) continue;

                // Soft translucent tint inside target box
                canvas.drawRect(l, t, r, b, fillPaint);

                // Stark L-shaped corner targeting brackets
                float cl = Math.min(34f, Math.min(bw, bh) * 0.28f);
                canvas.drawLine(l, t, l + cl, t, boxPaint);
                canvas.drawLine(l, t, l, t + cl, boxPaint);
                canvas.drawLine(r, t, r - cl, t, boxPaint);
                canvas.drawLine(r, t, r, t + cl, boxPaint);
                canvas.drawLine(l, b, l + cl, b, boxPaint);
                canvas.drawLine(l, b, l, b - cl, boxPaint);
                canvas.drawLine(r, b, r - cl, b, boxPaint);
                canvas.drawLine(r, b, r, b - cl, boxPaint);

                // Tiny center reticle
                float cx = (l + r) * 0.5f;
                float cy = (t + b) * 0.5f;
                canvas.drawLine(cx - 10f, cy, cx + 10f, cy, retPaint);
                canvas.drawLine(cx, cy - 10f, cx, cy + 10f, retPaint);

                // Floating Stark label pill
                String tag = " " + d.label + " ";
                float tw = tagTextPaint.measureText(tag);
                float th = 36f;
                float ty = (t - th - 6f > 110f) ? (t - th - 6f) : (t + 6f);
                float tx = Math.max(12f, Math.min(l, w - tw - 24f));
                RectF pill = new RectF(tx, ty, tx + tw + 14f, ty + th);
                tagBgPaint.setAlpha(Math.round(204f * fade));
                canvas.drawRoundRect(pill, 6f, 6f, tagBgPaint);
                boxPaint.setStrokeWidth(2.5f);
                canvas.drawRoundRect(pill, 6f, 6f, boxPaint);
                boxPaint.setStrokeWidth(5f);
                tagTextPaint.setColor(accent);
                canvas.drawText(tag, tx + 7f, ty + 26f, tagTextPaint);
            }
        }
    }

    private void openLiveVisionOverlay(final String target) {
        closeCameraOverlay();
        liveVisionActive = true;
        liveVisionPaused = false;
        liveFrameBusy = false;
        liveVisionTarget = target != null ? target : "";

        camOverlay = new FrameLayout(this);
        camOverlay.setBackgroundColor(Color.BLACK);

        SurfaceView sv = new SurfaceView(this);
        camOverlay.addView(sv, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT));

        liveHudView = new LiveHudOverlayView(this);
        camOverlay.addView(liveHudView, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT));

        liveTopHud = new TextView(this);
        String topTxt = liveVisionTarget.isEmpty()
                ? "FRIDAY // LIVE NEURAL OPTICS · INITIALIZING..."
                : ("FRIDAY // HUNTING: " + liveVisionTarget.toUpperCase() + " · SCANNING...");
        liveTopHud.setText(topTxt);
        liveTopHud.setTextColor(0xFF00E5FF);
        liveTopHud.setTextSize(12);
        liveTopHud.setTypeface(Typeface.create(Typeface.MONOSPACE, Typeface.BOLD));
        liveTopHud.setGravity(Gravity.CENTER);
        liveTopHud.setBackgroundColor(0xAA010B14);
        liveTopHud.setPadding(16, 30, 16, 18);
        camOverlay.addView(liveTopHud, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.WRAP_CONTENT, Gravity.TOP));

        LinearLayout bottomWrap = new LinearLayout(this);
        bottomWrap.setOrientation(LinearLayout.VERTICAL);
        bottomWrap.setBackgroundColor(0xBB010A12);
        bottomWrap.setPadding(20, 16, 20, 32);

        liveSceneHud = new TextView(this);
        liveSceneHud.setText("STREAMING LIVE FRAMES TO RTX 3050 Ti...");
        liveSceneHud.setTextColor(0xFFE6F6FF);
        liveSceneHud.setTextSize(12);
        liveSceneHud.setTypeface(Typeface.create(Typeface.MONOSPACE, Typeface.BOLD));
        liveSceneHud.setGravity(Gravity.CENTER);
        liveSceneHud.setPadding(8, 4, 8, 16);
        bottomWrap.addView(liveSceneHud);

        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.HORIZONTAL);
        bar.setGravity(Gravity.CENTER);

        final Button modeBtn = makeHudButton("TURBO: YOLO11", 0xFF00FFA3);
        modeBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                pulseHaptic(18);
                if ("turbo".equals(liveVisionEngine)) {
                    liveVisionEngine = "llm";
                    modeBtn.setText("AI: QWEN-VL");
                    modeBtn.setTextColor(0xFF00E5FF);
                    GradientDrawable gd = new GradientDrawable();
                    gd.setColor(0xCC041420);
                    gd.setCornerRadius(999);
                    gd.setStroke(3, 0xFF00E5FF);
                    modeBtn.setBackground(gd);
                    if (liveSceneHud != null) liveSceneHud.setText("SWITCHED TO QWEN2.5-VL OPEN-VOCAB AI...");
                } else {
                    liveVisionEngine = "turbo";
                    modeBtn.setText("TURBO: YOLO11");
                    modeBtn.setTextColor(0xFF00FFA3);
                    GradientDrawable gd = new GradientDrawable();
                    gd.setColor(0xCC041420);
                    gd.setCornerRadius(999);
                    gd.setStroke(3, 0xFF00FFA3);
                    modeBtn.setBackground(gd);
                    if (liveSceneHud != null) liveSceneHud.setText("SWITCHED TO YOLO11N TURBO ENGINE...");
                }
            }
        });

        final Button pauseBtn = makeHudButton("PAUSE", 0xFFFFB300);
        pauseBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                liveVisionPaused = !liveVisionPaused;
                pauseBtn.setText(liveVisionPaused ? "RESUME" : "PAUSE");
                if (liveSceneHud != null) {
                    liveSceneHud.setText(liveVisionPaused ? "SCAN PAUSED — LIVE FEED ACTIVE" : "RESUMING NEURAL OPTICS...");
                }
            }
        });

        Button closeBtn = makeHudButton("EXIT", 0xFFFF3358);
        closeBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                closeCameraOverlay();
            }
        });

        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f);
        lp.setMargins(6, 0, 6, 0);
        bar.addView(modeBtn, lp);
        bar.addView(pauseBtn, lp);
        bar.addView(closeBtn, lp);
        bottomWrap.addView(bar);

        camOverlay.addView(bottomWrap, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM));

        rootLayout.addView(camOverlay, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT));

        sv.getHolder().addCallback(new SurfaceHolder.Callback() {
            @Override
            public void surfaceCreated(SurfaceHolder holder) {
                try {
                    camera = Camera.open(0);
                    camera.setDisplayOrientation(90);
                    Camera.Parameters params = camera.getParameters();
                    List<String> modes = params.getSupportedFocusModes();
                    if (modes != null && modes.contains(Camera.Parameters.FOCUS_MODE_CONTINUOUS_VIDEO)) {
                        params.setFocusMode(Camera.Parameters.FOCUS_MODE_CONTINUOUS_VIDEO);
                    } else if (modes != null && modes.contains(Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE)) {
                        params.setFocusMode(Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE);
                    }
                    // Pick a 16:9 / tall preview size (~640x360 or 800x450) to match J6's 18.5:9 screen with zero stretch
                    List<Camera.Size> sizes = params.getSupportedPreviewSizes();
                    Camera.Size chosen = null;
                    double bestScore = 1e9;
                    if (sizes != null) {
                        for (Camera.Size s : sizes) {
                            if (s.width < 320 || s.width > 960) continue;
                            double ratio = (double) s.width / Math.max(1, s.height);
                            double score = Math.abs(ratio - 1.777) * 500.0 + Math.abs(s.width - 640);
                            if (score < bestScore) {
                                bestScore = score;
                                chosen = s;
                            }
                        }
                    }
                    if (chosen != null) {
                        params.setPreviewSize(chosen.width, chosen.height);
                    }
                    camera.setParameters(params);
                    camera.setPreviewDisplay(holder);
                    final Camera.Size prevSize = camera.getParameters().getPreviewSize();
                    final int prevFmt = camera.getParameters().getPreviewFormat();
                    final int bitsPerPixel = ImageFormat.getBitsPerPixel(prevFmt);
                    final int bufSize = prevSize.width * prevSize.height * (bitsPerPixel > 0 ? bitsPerPixel : 12) / 8;

                    // Pre-allocate 2 reusable NV21 buffers -> ZERO per-frame GC pauses on Galaxy J6!
                    camera.addCallbackBuffer(new byte[bufSize]);
                    camera.addCallbackBuffer(new byte[bufSize]);
                    final byte[] workBuf = new byte[bufSize];

                    camera.setPreviewCallbackWithBuffer(new Camera.PreviewCallback() {
                        @Override
                        public void onPreviewFrame(byte[] data, Camera cam) {
                            if (data == null) return;
                            if (!liveVisionActive || liveVisionPaused || liveFrameBusy) {
                                try { cam.addCallbackBuffer(data); } catch (Exception ignored) {}
                                return;
                            }
                            liveFrameBusy = true;
                            System.arraycopy(data, 0, workBuf, 0, Math.min(data.length, workBuf.length));
                            try { cam.addCallbackBuffer(data); } catch (Exception ignored) {}
                            final int pw = prevSize.width;
                            final int ph = prevSize.height;
                            liveExec.execute(new Runnable() {
                                @Override
                                public void run() {
                                    processLiveVisionFrame(workBuf, pw, ph, prevFmt);
                                }
                            });
                        }
                    });
                    camera.startPreview();
                } catch (Exception e) {
                    closeCameraOverlay();
                    evalJs("window.onFridayVisionError && window.onFridayVisionError(" + JSONObject.quote("Live camera error: " + e.getMessage()) + ")");
                }
            }
            @Override public void surfaceChanged(SurfaceHolder h, int f, int w, int ht) {}
            @Override public void surfaceDestroyed(SurfaceHolder h) { releaseCamera(); }
        });
    }

    private void processLiveVisionFrame(byte[] nv21, int width, int height, int format) {
        try {
            // Single hardware-accelerated YUV->JPEG encode. No Bitmap decode/rotate/re-encode on the J6:
            // the laptop rotates the frame (rot=90), which removes ~70% of per-frame phone CPU work.
            YuvImage yuv = new YuvImage(nv21, format, width, height, null);
            ByteArrayOutputStream jpegOut = new ByteArrayOutputStream(32768);
            yuv.compressToJpeg(new Rect(0, 0, width, height), "turbo".equals(liveVisionEngine) ? 60 : 70, jpegOut);
            byte[] jpeg = jpegOut.toByteArray();

            if (!liveVisionActive) return;

            String urlStr = FRIDAY_URL + "api/vision/live?rot=90&engine=" + liveVisionEngine;
            if (liveVisionTarget != null && !liveVisionTarget.isEmpty()) {
                urlStr += "&target=" + URLEncoder.encode(liveVisionTarget, "UTF-8");
            }
            HttpURLConnection conn = (HttpURLConnection) new URL(urlStr).openConnection();
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setConnectTimeout(6000);
            conn.setReadTimeout(22000);
            conn.setRequestProperty("Content-Type", "image/jpeg");
            conn.setFixedLengthStreamingMode(jpeg.length);
            OutputStream os = conn.getOutputStream();
            os.write(jpeg);
            os.flush();
            os.close();

            int code = conn.getResponseCode();
            InputStream is = (code >= 200 && code < 400) ? conn.getInputStream() : conn.getErrorStream();
            ByteArrayOutputStream resp = new ByteArrayOutputStream();
            byte[] rb = new byte[4096];
            int rn;
            while (is != null && (rn = is.read(rb)) != -1) resp.write(rb, 0, rn);

            if (!liveVisionActive) return;
            JSONObject obj = new JSONObject(resp.toString("UTF-8"));
            final List<LiveDetection> list = new ArrayList<>();
            JSONArray arr = obj.optJSONArray("objects");
            if (arr != null) {
                for (int i = 0; i < arr.length(); i++) {
                    JSONObject it = arr.optJSONObject(i);
                    if (it == null) continue;
                    String lbl = it.optString("label", "");
                    JSONArray box = it.optJSONArray("box");
                    if (lbl.isEmpty() || box == null || box.length() != 4) continue;
                    list.add(new LiveDetection(
                            lbl,
                            (float) box.optDouble(0, 0),
                            (float) box.optDouble(1, 0),
                            (float) box.optDouble(2, 0),
                            (float) box.optDouble(3, 0)
                    ));
                }
            }
            final String scene = obj.optString("scene", "SCANNING...");
            final String model = obj.optString("model", "VISION");
            final int ms = obj.optInt("ms", 0);

            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    if (!liveVisionActive) return;
                    if (liveHudView != null) liveHudView.updateDetections(list);
                    if (liveTopHud != null) {
                        String hdr = "LIVE OPTICS · " + list.size() + " TARGET" + (list.size() == 1 ? "" : "S")
                                + " · " + ms + "ms · " + model.toUpperCase();
                        liveTopHud.setText(hdr);
                    }
                    if (liveSceneHud != null) {
                        liveSceneHud.setText(scene.toUpperCase());
                    }
                }
            });
        } catch (final Exception e) {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    if (liveVisionActive && liveSceneHud != null) {
                        liveSceneHud.setText("RECONNECTING OPTICS: " + e.getMessage());
                    }
                }
            });
        } finally {
            liveFrameBusy = false;
        }
    }

    private void releaseCamera() {
        liveVisionActive = false;
        liveFrameBusy = false;
        if (camera != null) {
            try { camera.setPreviewCallbackWithBuffer(null); } catch (Exception ignored) {}
            try { camera.setPreviewCallback(null); } catch (Exception ignored) {}
            try { camera.stopPreview(); } catch (Exception ignored) {}
            try { camera.release(); } catch (Exception ignored) {}
            camera = null;
        }
    }

    private void closeCameraOverlay() {
        liveVisionActive = false;
        liveVisionPaused = false;
        liveFrameBusy = false;
        liveHudView = null;
        liveTopHud = null;
        liveSceneHud = null;
        releaseCamera();
        if (camOverlay != null && rootLayout != null) {
            rootLayout.removeView(camOverlay);
            camOverlay = null;
        }
    }

    private static byte[] wrapWav(byte[] pcm, int sampleRate, int channels, int bits) {
        int byteRate = sampleRate * channels * bits / 8;
        int totalDataLen = pcm.length + 36;
        byte[] h = new byte[44 + pcm.length];
        h[0] = 'R'; h[1] = 'I'; h[2] = 'F'; h[3] = 'F';
        h[4] = (byte) (totalDataLen & 0xff); h[5] = (byte) ((totalDataLen >> 8) & 0xff);
        h[6] = (byte) ((totalDataLen >> 16) & 0xff); h[7] = (byte) ((totalDataLen >> 24) & 0xff);
        h[8] = 'W'; h[9] = 'A'; h[10] = 'V'; h[11] = 'E';
        h[12] = 'f'; h[13] = 'm'; h[14] = 't'; h[15] = ' ';
        h[16] = 16; h[20] = 1; h[22] = (byte) channels;
        h[24] = (byte) (sampleRate & 0xff); h[25] = (byte) ((sampleRate >> 8) & 0xff);
        h[26] = (byte) ((sampleRate >> 16) & 0xff); h[27] = (byte) ((sampleRate >> 24) & 0xff);
        h[28] = (byte) (byteRate & 0xff); h[29] = (byte) ((byteRate >> 8) & 0xff);
        h[30] = (byte) ((byteRate >> 16) & 0xff); h[31] = (byte) ((byteRate >> 24) & 0xff);
        h[32] = (byte) (channels * bits / 8); h[34] = (byte) bits;
        h[36] = 'd'; h[37] = 'a'; h[38] = 't'; h[39] = 'a';
        h[40] = (byte) (pcm.length & 0xff); h[41] = (byte) ((pcm.length >> 8) & 0xff);
        h[42] = (byte) ((pcm.length >> 16) & 0xff); h[43] = (byte) ((pcm.length >> 24) & 0xff);
        System.arraycopy(pcm, 0, h, 44, pcm.length);
        return h;
    }

    private void releasePlayerKeepFlags() {
        if (mediaPlayer != null) {
            try { mediaPlayer.stop(); } catch (Exception ignored) {}
            try { mediaPlayer.release(); } catch (Exception ignored) {}
            mediaPlayer = null;
        }
    }

    private void releasePlayer() {
        releasePlayerKeepFlags();
        isPlayingTts = false;
        followUpAfterAudio = false;
        muteMicUntilMs = System.currentTimeMillis() + 520L;
    }

    @Override
    protected void onDestroy() {
        appAlive = false;
        if (powerReceiver != null) {
            try { unregisterReceiver(powerReceiver); } catch (Exception ignored) {}
            powerReceiver = null;
        }
        if (cpuWakeLock != null && cpuWakeLock.isHeld()) {
            try { cpuWakeLock.release(); } catch (Exception ignored) {}
        }
        closeCameraOverlay();
        releasePlayer();
        super.onDestroy();
    }

    @Override
    public void onBackPressed() {
        if (camOverlay != null) {
            closeCameraOverlay();
            evalJs("window.onFridayVisionError && window.onFridayVisionError('Capture cancelled')");
            return;
        }
    }
}
