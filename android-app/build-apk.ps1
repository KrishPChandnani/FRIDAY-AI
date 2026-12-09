$ErrorActionPreference = "Stop"
$appDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$buildDir = Join-Path $appDir "build"
$sdk = "$env:LOCALAPPDATA\Android\Sdk"
$bt = "$sdk\build-tools\36.0.0"
$androidJar = "$sdk\platforms\android-35\android.jar"
$jdk = "C:\Program Files\Android\Android Studio\jbr\bin"
$env:JAVA_HOME = "C:\Program Files\Android\Android Studio\jbr"
$env:PATH = "$jdk;$env:PATH"

Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $buildDir
New-Item -ItemType Directory -Force -Path "$buildDir\res_flat", "$buildDir\gen", "$buildDir\classes", "$buildDir\dex" | Out-Null

Write-Host "[1/6] Compiling resources with aapt2..." -ForegroundColor Cyan
& "$bt\aapt2.exe" compile --dir "$appDir\res" -o "$buildDir\res_flat\resources.zip"

Write-Host "[2/6] Linking resources & generating R.java..." -ForegroundColor Cyan
& "$bt\aapt2.exe" link -o "$buildDir\unsigned.apk" `
  -I $androidJar `
  --manifest "$appDir\AndroidManifest.xml" `
  --java "$buildDir\gen" `
  "$buildDir\res_flat\resources.zip"

Write-Host "[3/6] Compiling Java..." -ForegroundColor Cyan
& "$jdk\javac.exe" -source 1.8 -target 1.8 -classpath $androidJar `
  -d "$buildDir\classes" `
  "$appDir\src\com\krish\friday\MainActivity.java" `
  "$buildDir\gen\com\krish\friday\R.java"

Write-Host "[4/6] Converting bytecode to DEX with d8..." -ForegroundColor Cyan
$classFiles = Get-ChildItem -Recurse "$buildDir\classes" -Filter *.class | ForEach-Object { $_.FullName }
& "$jdk\java.exe" -cp "$bt\lib\d8.jar" com.android.tools.r8.D8 --min-api 26 --lib $androidJar --output "$buildDir\dex" $classFiles
if ($LASTEXITCODE -ne 0) { throw "d8 failed" }

Write-Host "[5/6] Packaging & zipaligning APK..." -ForegroundColor Cyan
Copy-Item "$buildDir\unsigned.apk" "$buildDir\with_dex.apk"
Push-Location "$buildDir\dex"
& "$jdk\jar.exe" uf "$buildDir\with_dex.apk" classes.dex
Pop-Location
& "$bt\zipalign.exe" -f 4 "$buildDir\with_dex.apk" "$buildDir\aligned.apk"

Write-Host "[6/6] Signing FRIDAY.apk..." -ForegroundColor Cyan
$ks = Join-Path $appDir "friday-debug.keystore"
if (-not (Test-Path $ks)) {
    & "$jdk\keytool.exe" -genkeypair -v -keystore $ks -storepass friday123 -keypass friday123 -alias friday -keyalg RSA -keysize 2048 -validity 10000 -dname "CN=FRIDAY,O=Krish,C=US"
}
$outApk = Join-Path (Split-Path -Parent $appDir) "FRIDAY.apk"
& "$jdk\java.exe" -jar "$bt\lib\apksigner.jar" sign --ks $ks --ks-pass pass:friday123 --key-pass pass:friday123 --ks-key-alias friday --out $outApk "$buildDir\aligned.apk"
& "$jdk\java.exe" -jar "$bt\lib\apksigner.jar" verify $outApk
Write-Host "BUILT SUCCESSFULLY: $outApk" -ForegroundColor Green
