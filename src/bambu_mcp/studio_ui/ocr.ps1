# Windows' built-in OCR (Windows.Media.Ocr) on a PNG. One line per text line:
# left <TAB> top <TAB> right <TAB> bottom <TAB> text   (image pixels)
# Needs Windows PowerShell 5.1 (powershell.exe): pwsh 7 has no WinRT projection.
param([string]$png)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, [Type]$t) { $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $task.Wait() | Out-Null; $task.Result }
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($png)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bmp = Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
$res = Await ($eng.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
foreach ($line in $res.Lines) {
    $l = 1e9; $t = 1e9; $r = -1; $b = -1
    foreach ($wd in $line.Words) {
        $rc = $wd.BoundingRect
        $x0 = [double]$rc.X; $y0 = [double]$rc.Y; $x1 = $x0 + [double]$rc.Width; $y1 = $y0 + [double]$rc.Height
        if ($x0 -lt $l) { $l = $x0 }; if ($y0 -lt $t) { $t = $y0 }; if ($x1 -gt $r) { $r = $x1 }; if ($y1 -gt $b) { $b = $y1 }
    }
    "{0}`t{1}`t{2}`t{3}`t{4}" -f [int]$l, [int]$t, [int]$r, [int]$b, $line.Text
}
