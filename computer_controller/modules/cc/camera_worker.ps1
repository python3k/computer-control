param(
    [string]$DeviceName = 'Integrated Webcam'
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
Add-Type -AssemblyName System.Drawing

$null = [Windows.Devices.Enumeration.DeviceInformation, Windows.Devices.Enumeration, ContentType = WindowsRuntime]
$null = [Windows.Devices.Enumeration.DeviceInformationCollection, Windows.Devices.Enumeration, ContentType = WindowsRuntime]
$null = [Windows.Devices.Enumeration.DeviceClass, Windows.Devices.Enumeration, ContentType = WindowsRuntime]
$null = [Windows.Media.Capture.MediaCapture, Windows.Media.Capture, ContentType = WindowsRuntime]
$null = [Windows.Media.Capture.MediaCaptureInitializationSettings, Windows.Media.Capture, ContentType = WindowsRuntime]
$null = [Windows.Media.Capture.StreamingCaptureMode, Windows.Media.Capture, ContentType = WindowsRuntime]
$null = [Windows.Media.Capture.MediaCaptureSharingMode, Windows.Media.Capture, ContentType = WindowsRuntime]
$null = [Windows.Media.Capture.MediaStreamType, Windows.Media.Capture, ContentType = WindowsRuntime]
$null = [Windows.Media.Capture.LowLagPhotoCapture, Windows.Media.Capture, ContentType = WindowsRuntime]
$null = [Windows.Media.Capture.CapturedPhoto, Windows.Media.Capture, ContentType = WindowsRuntime]
$null = [Windows.Media.MediaProperties.ImageEncodingProperties, Windows.Media.MediaProperties, ContentType = WindowsRuntime]
$null = [Windows.Media.MediaProperties.MediaEncodingProfile, Windows.Media.MediaProperties, ContentType = WindowsRuntime]
$null = [Windows.Media.MediaProperties.VideoEncodingQuality, Windows.Media.MediaProperties, ContentType = WindowsRuntime]
$null = [Windows.Media.Editing.MediaClip, Windows.Media.Editing, ContentType = WindowsRuntime]
$null = [Windows.Media.Editing.MediaComposition, Windows.Media.Editing, ContentType = WindowsRuntime]
$null = [Windows.Media.Editing.VideoFramePrecision, Windows.Media.Editing, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.ImageStream, Windows.Graphics.Imaging, ContentType = WindowsRuntime]
$null = [Windows.Storage.StorageFolder, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Storage.CreationCollisionOption, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.DataReader, Windows.Storage.Streams, ContentType = WindowsRuntime]

$script:CcAsTaskForOperation = [System.WindowsRuntimeSystemExtensions].GetMethods() |
    Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } |
    Select-Object -First 1

$script:CcAsTaskForAction = [System.WindowsRuntimeSystemExtensions].GetMethods() |
    Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' } |
    Select-Object -First 1

# Provisional: HRESULT to error code mapping from Media Foundation documentation, not yet seen on this camera.
# The first live run with the camera held by another app settles it (Q50_BUSY_CAMERA_HRESULTS_UNVERIFIED).
$script:CcErrorCodeByHResult = @{
    '0xC00D3704' = 'CAMERA_BUSY'
    '0xC00DABE1' = 'CAMERA_BUSY'
    '0x80070020' = 'CAMERA_BUSY'
    '0xC00DABE0' = 'CAMERA_NOT_PRESENT'
    '0x80070490' = 'CAMERA_NOT_PRESENT'
    '0x80070005' = 'CAMERA_ACCESS_DENIED'
}

# Provisional: dark threshold on a 0 to 255 mean brightness scale, picked without a measurement.
# Tune from the mean_brightness the first runs return, shutter open and closed (Q49_DARK_THRESHOLD_UNTUNED).
$script:CcDarkMeanBrightness = 20

$script:CcUtf8 = New-Object System.Text.UTF8Encoding $false
$script:CcReader = New-Object System.IO.StreamReader ([Console]::OpenStandardInput()), $script:CcUtf8
$script:CcWriter = New-Object System.IO.StreamWriter ([Console]::OpenStandardOutput()), $script:CcUtf8
$script:CcWriter.AutoFlush = $true

function Write-CcEvent {
    param($Value)
    $json = $Value | ConvertTo-Json -Compress -Depth 6
    $script:CcWriter.Write($json + "`n")
}

function New-CcFailure {
    param([string]$Code, [string]$Message, [string]$HResult = '')
    $failure = New-Object System.Exception $Message
    $failure.Data['cc_code'] = $Code
    $failure.Data['cc_hresult'] = $HResult
    return $failure
}

function ConvertTo-CcFailure {
    param([System.Exception]$Exception, [string]$Step)
    $current = $Exception
    while ($null -ne $current) {
        if ($current.Data.Contains('cc_code')) { return $current }
        if ($null -eq $current.InnerException) { break }
        $current = $current.InnerException
    }
    $hresult = '0x{0:X8}' -f $current.HResult
    $code = 'CAPTURE_FAILED'
    if ($script:CcErrorCodeByHResult.ContainsKey($hresult)) { $code = $script:CcErrorCodeByHResult[$hresult] }
    return New-CcFailure -Code $code -Message "$Step failed: $($current.Message)" -HResult $hresult
}

function Get-CcRemainingMs {
    param([datetime]$Deadline)
    $remaining = ($Deadline - (Get-Date)).TotalMilliseconds
    if ($remaining -lt 0) { return 0 }
    return [int]$remaining
}

function Wait-CcTask {
    param([System.Threading.Tasks.Task]$Task, [datetime]$Deadline, [string]$Step)
    $remainingMs = Get-CcRemainingMs -Deadline $Deadline
    $finished = $false
    try {
        $finished = $Task.Wait($remainingMs)
    } catch {
        throw (ConvertTo-CcFailure -Exception $_.Exception -Step $Step)
    }
    if (-not $finished) {
        throw (New-CcFailure -Code 'TIMEOUT' -Message "$Step did not finish before the time limit")
    }
}

function Wait-CcOperation {
    param($Operation, [type]$ResultType, [datetime]$Deadline, [string]$Step)
    $asTask = $script:CcAsTaskForOperation.MakeGenericMethod($ResultType)
    $task = $asTask.Invoke($null, @($Operation))
    Wait-CcTask -Task $task -Deadline $Deadline -Step $Step
    return $task.Result
}

function Wait-CcAction {
    param($Action, [datetime]$Deadline, [string]$Step)
    $task = $script:CcAsTaskForAction.Invoke($null, @($Action))
    Wait-CcTask -Task $task -Deadline $Deadline -Step $Step
}

function Enter-CcCameraLock {
    $cameraLock = New-Object System.Threading.Mutex($false, 'Local\cc-poc-camera')
    $acquired = $false
    try {
        $acquired = $cameraLock.WaitOne(0)
    } catch [System.Threading.AbandonedMutexException] {
        $acquired = $true
    }
    if (-not $acquired) {
        $cameraLock.Dispose()
        throw (New-CcFailure -Code 'CAMERA_BUSY' -Message 'Another CC worker or proof-of-concept script is using the camera')
    }
    return $cameraLock
}

function Exit-CcCameraLock {
    param($CameraLock)
    if ($null -eq $CameraLock) { return }
    $CameraLock.ReleaseMutex()
    $CameraLock.Dispose()
}

function Get-CcCameras {
    param([datetime]$Deadline)
    $videoCaptureClass = [Windows.Devices.Enumeration.DeviceClass]::VideoCapture
    $operation = [Windows.Devices.Enumeration.DeviceInformation]::FindAllAsync($videoCaptureClass)
    return Wait-CcOperation -Operation $operation -ResultType ([Windows.Devices.Enumeration.DeviceInformationCollection]) -Deadline $Deadline -Step 'Finding the camera'
}

function Find-CcCamera {
    param([datetime]$Deadline)
    $devices = Get-CcCameras -Deadline $Deadline
    $device = $devices | Where-Object { $_.Name -eq $DeviceName -and $_.IsEnabled } | Select-Object -First 1
    if ($null -eq $device) {
        $seenNames = ($devices | ForEach-Object { $_.Name }) -join ', '
        throw (New-CcFailure -Code 'CAMERA_NOT_PRESENT' -Message "No enabled camera named '$DeviceName' (seen: $seenNames)")
    }
    return $device
}

function Initialize-CcCamera {
    param($Capture, $Device, [datetime]$Deadline)
    $settings = New-Object Windows.Media.Capture.MediaCaptureInitializationSettings
    $settings.VideoDeviceId = $Device.Id
    $settings.StreamingCaptureMode = [Windows.Media.Capture.StreamingCaptureMode]::Video
    $settings.SharingMode = [Windows.Media.Capture.MediaCaptureSharingMode]::ExclusiveControl
    $operation = $Capture.InitializeAsync($settings)
    Wait-CcAction -Action $operation -Deadline $Deadline -Step 'Opening the camera'
}

function Close-CcCamera {
    param($Capture)
    if ($null -eq $Capture) { return }
    try {
        ([System.IDisposable]$Capture).Dispose()
    } catch {
        [Console]::Error.WriteLine("camera worker: closing the camera failed: $($_.Exception.Message)")
    }
}

function Read-CcStreamBytes {
    param($RandomAccessStream, [datetime]$Deadline)
    $size = [uint32]$RandomAccessStream.Size
    $inputStream = $RandomAccessStream.GetInputStreamAt(0)
    $reader = New-Object Windows.Storage.Streams.DataReader($inputStream)
    try {
        $loadOperation = $reader.LoadAsync($size)
        $loaded = Wait-CcOperation -Operation $loadOperation -ResultType ([uint32]) -Deadline $Deadline -Step 'Reading the image'
        $bytes = New-Object byte[] $loaded
        $reader.ReadBytes($bytes)
        return ,$bytes
    } finally {
        $reader.Dispose()
    }
}

function Get-CcScaledSize {
    param([int]$Width, [int]$Height, [int]$MaxLongEdge)
    $longEdge = [Math]::Max($Width, $Height)
    if ($longEdge -le $MaxLongEdge) { return @($Width, $Height) }
    $scale = $MaxLongEdge / $longEdge
    $scaledWidth = [int][Math]::Round($Width * $scale)
    $scaledHeight = [int][Math]::Round($Height * $scale)
    return @($scaledWidth, $scaledHeight)
}

function Measure-CcMeanBrightness {
    param([System.Drawing.Image]$Image)
    $sample = New-Object System.Drawing.Bitmap 32, 24
    $graphics = [System.Drawing.Graphics]::FromImage($sample)
    try {
        $graphics.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBilinear
        $graphics.DrawImage($Image, 0, 0, 32, 24)
    } finally {
        $graphics.Dispose()
    }
    $total = 0.0
    for ($y = 0; $y -lt 24; $y++) {
        for ($x = 0; $x -lt 32; $x++) {
            $pixel = $sample.GetPixel($x, $y)
            $total += 0.299 * $pixel.R + 0.587 * $pixel.G + 0.114 * $pixel.B
        }
    }
    $sample.Dispose()
    return [Math]::Round($total / (32 * 24), 1)
}

function Save-CcJpeg {
    param([byte[]]$ImageBytes, [string]$Path, [int]$MaxLongEdge)
    $sourceStream = New-Object System.IO.MemoryStream (, $ImageBytes)
    $original = [System.Drawing.Image]::FromStream($sourceStream)
    try {
        $size = Get-CcScaledSize -Width $original.Width -Height $original.Height -MaxLongEdge $MaxLongEdge
        $resized = New-Object System.Drawing.Bitmap $size[0], $size[1]
        try {
            $graphics = [System.Drawing.Graphics]::FromImage($resized)
            try {
                $graphics.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
                $graphics.DrawImage($original, 0, 0, $size[0], $size[1])
            } finally {
                $graphics.Dispose()
            }
            $jpegCodec = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object { $_.MimeType -eq 'image/jpeg' } | Select-Object -First 1
            $encoderParameters = New-Object System.Drawing.Imaging.EncoderParameters 1
            $encoderParameters.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter ([System.Drawing.Imaging.Encoder]::Quality, [long]85)
            $resized.Save($Path, $jpegCodec, $encoderParameters)
            $meanBrightness = Measure-CcMeanBrightness -Image $resized
            return [ordered]@{
                path            = $Path
                width           = $size[0]
                height          = $size[1]
                mean_brightness = $meanBrightness
                dark            = ($meanBrightness -lt $script:CcDarkMeanBrightness)
            }
        } finally {
            $resized.Dispose()
        }
    } finally {
        $original.Dispose()
        $sourceStream.Dispose()
    }
}

function New-CcFileStem {
    param([string]$Kind)
    $stamp = Get-Date -Format 'yyyyMMdd_HHmmss_fff'
    return "cc_${Kind}_$stamp"
}

function Get-CcStillBytes {
    param([int]$SettleMs, [datetime]$Deadline)
    $device = Find-CcCamera -Deadline $Deadline
    $capture = $null
    $lowLagCapture = $null
    try {
        $capture = New-Object Windows.Media.Capture.MediaCapture
        Initialize-CcCamera -Capture $capture -Device $device -Deadline $Deadline
        $jpegProperties = [Windows.Media.MediaProperties.ImageEncodingProperties]::CreateJpeg()
        $prepareOperation = $capture.PrepareLowLagPhotoCaptureAsync($jpegProperties)
        $lowLagCapture = Wait-CcOperation -Operation $prepareOperation -ResultType ([Windows.Media.Capture.LowLagPhotoCapture]) -Deadline $Deadline -Step 'Preparing the still'
        Start-Sleep -Milliseconds $SettleMs
        $captureOperation = $lowLagCapture.CaptureAsync()
        $photo = Wait-CcOperation -Operation $captureOperation -ResultType ([Windows.Media.Capture.CapturedPhoto]) -Deadline $Deadline -Step 'Taking the still'
        $jpegBytes = Read-CcStreamBytes -RandomAccessStream $photo.Frame -Deadline $Deadline
        return ,$jpegBytes
    } finally {
        if ($null -ne $lowLagCapture) {
            try {
                $finishOperation = $lowLagCapture.FinishAsync()
                $finishDeadline = (Get-Date).AddSeconds(3)
                Wait-CcAction -Action $finishOperation -Deadline $finishDeadline -Step 'Finishing the still capture'
            } catch {
                [Console]::Error.WriteLine("camera worker: finishing the still capture failed: $($_.Exception.Message)")
            }
        }
        Close-CcCamera -Capture $capture
    }
}

function Invoke-CcSnapshot {
    param($Command)
    $stopwatch = [System.Diagnostics.Stopwatch]::StartNew()
    $deadline = (Get-Date).AddSeconds([double]$Command.timeout_s)
    $cameraLock = Enter-CcCameraLock
    try {
        $jpegBytes = Get-CcStillBytes -SettleMs ([int]$Command.settle_ms) -Deadline $deadline
    } finally {
        Exit-CcCameraLock -CameraLock $cameraLock
    }
    $captureSeconds = [Math]::Round($stopwatch.Elapsed.TotalSeconds, 2)
    $fileStem = New-CcFileStem -Kind 'snapshot'
    $imagePath = Join-Path $Command.out_dir "$fileStem.jpg"
    $saved = Save-CcJpeg -ImageBytes $jpegBytes -Path $imagePath -MaxLongEdge ([int]$Command.max_edge_px)
    return [ordered]@{
        path            = $saved.path
        width           = $saved.width
        height          = $saved.height
        capture_s       = $captureSeconds
        dark            = $saved.dark
        mean_brightness = $saved.mean_brightness
    }
}

function Get-CcRecordSize {
    param($Capture)
    $recordType = [Windows.Media.Capture.MediaStreamType]::VideoRecord
    $recordProperties = $Capture.VideoDeviceController.GetMediaStreamProperties($recordType)
    $width = [int]$recordProperties.Width
    $height = [int]$recordProperties.Height
    if ($width -le 0 -or $height -le 0) { return @(1280, 720) }
    return @($width, $height)
}

function Invoke-CcRecording {
    param([int]$Seconds, [string]$OutFolder, [string]$FileName, [datetime]$Deadline)
    $device = Find-CcCamera -Deadline $Deadline
    $capture = $null
    $recording = $false
    try {
        $capture = New-Object Windows.Media.Capture.MediaCapture
        Initialize-CcCamera -Capture $capture -Device $device -Deadline $Deadline
        $recordSize = Get-CcRecordSize -Capture $capture
        $folderOperation = [Windows.Storage.StorageFolder]::GetFolderFromPathAsync($OutFolder)
        $folder = Wait-CcOperation -Operation $folderOperation -ResultType ([Windows.Storage.StorageFolder]) -Deadline $Deadline -Step 'Opening the output folder'
        $replaceExisting = [Windows.Storage.CreationCollisionOption]::ReplaceExisting
        $fileOperation = $folder.CreateFileAsync($FileName, $replaceExisting)
        $file = Wait-CcOperation -Operation $fileOperation -ResultType ([Windows.Storage.StorageFile]) -Deadline $Deadline -Step 'Creating the MP4 file'
        $encodingProfile = [Windows.Media.MediaProperties.MediaEncodingProfile]::CreateMp4([Windows.Media.MediaProperties.VideoEncodingQuality]::Auto)
        $encodingProfile.Audio = $null
        $startOperation = $capture.StartRecordToStorageFileAsync($encodingProfile, $file)
        Wait-CcAction -Action $startOperation -Deadline $Deadline -Step 'Starting the recording'
        $recording = $true
        $recordWatch = [System.Diagnostics.Stopwatch]::StartNew()
        Start-Sleep -Milliseconds ($Seconds * 1000)
        $stopOperation = $capture.StopRecordAsync()
        Wait-CcAction -Action $stopOperation -Deadline $Deadline -Step 'Stopping the recording'
        $recording = $false
        return [ordered]@{
            file        = $file
            seconds     = [Math]::Round($recordWatch.Elapsed.TotalSeconds, 2)
            record_size = $recordSize
        }
    } finally {
        if ($recording) {
            try {
                $stopOperation = $capture.StopRecordAsync()
                $stopDeadline = (Get-Date).AddSeconds(3)
                Wait-CcAction -Action $stopOperation -Deadline $stopDeadline -Step 'Stopping the recording after a failure'
            } catch {
                [Console]::Error.WriteLine("camera worker: stopping the recording failed: $($_.Exception.Message)")
            }
        }
        Close-CcCamera -Capture $capture
    }
}

function Save-CcClipFrames {
    param($File, [int]$Count, [int[]]$RecordSize, [string]$OutFolder, [string]$FileStem, [int]$MaxLongEdge, [datetime]$Deadline)
    $clipOperation = [Windows.Media.Editing.MediaClip]::CreateFromFileAsync($File)
    $clip = Wait-CcOperation -Operation $clipOperation -ResultType ([Windows.Media.Editing.MediaClip]) -Deadline $Deadline -Step 'Opening the MP4 for frames'
    $composition = New-Object Windows.Media.Editing.MediaComposition
    # PowerShell 5.1 sees Clips as a bare __ComObject without Add, so Add is called through the interface.
    $clipCollectionType = [System.Collections.Generic.ICollection[Windows.Media.Editing.MediaClip]]
    $addClip = $clipCollectionType.GetMethod('Add')
    $null = $addClip.Invoke($composition.Clips, @($clip))
    $durationTicks = $clip.OriginalDuration.Ticks
    $frameSize = Get-CcScaledSize -Width $RecordSize[0] -Height $RecordSize[1] -MaxLongEdge $MaxLongEdge
    $nearestFrame = [Windows.Media.Editing.VideoFramePrecision]::NearestFrame
    $savedFrames = @()
    for ($index = 0; $index -lt $Count; $index++) {
        $atTicks = [long]($durationTicks * ($index + 0.5) / $Count)
        $at = [TimeSpan]::FromTicks($atTicks)
        $thumbnailOperation = $composition.GetThumbnailAsync($at, $frameSize[0], $frameSize[1], $nearestFrame)
        $imageStream = Wait-CcOperation -Operation $thumbnailOperation -ResultType ([Windows.Graphics.Imaging.ImageStream]) -Deadline $Deadline -Step "Extracting frame $($index + 1)"
        $imageBytes = Read-CcStreamBytes -RandomAccessStream $imageStream -Deadline $Deadline
        $framePath = Join-Path $OutFolder ('{0}_frame{1:D2}.jpg' -f $FileStem, ($index + 1))
        $saved = Save-CcJpeg -ImageBytes $imageBytes -Path $framePath -MaxLongEdge $MaxLongEdge
        $savedFrames += [ordered]@{
            path   = $saved.path
            at_s   = [Math]::Round($at.TotalSeconds, 2)
            width  = $saved.width
            height = $saved.height
            dark   = $saved.dark
        }
    }
    return ,$savedFrames
}

function Invoke-CcClip {
    param($Command)
    $stopwatch = [System.Diagnostics.Stopwatch]::StartNew()
    $seconds = [int]$Command.seconds
    $recordDeadline = (Get-Date).AddSeconds($seconds + [double]$Command.record_extra_s)
    $fileStem = New-CcFileStem -Kind 'clip'
    $cameraLock = Enter-CcCameraLock
    try {
        $recorded = Invoke-CcRecording -Seconds $seconds -OutFolder $Command.out_dir -FileName "$fileStem.mp4" -Deadline $recordDeadline
    } finally {
        Exit-CcCameraLock -CameraLock $cameraLock
    }
    $captureSeconds = [Math]::Round($stopwatch.Elapsed.TotalSeconds, 2)
    $frames = @()
    $frameCount = [int]$Command.frames
    if ($frameCount -gt 0) {
        $framesDeadline = (Get-Date).AddSeconds([double]$Command.frames_timeout_s)
        $frames = Save-CcClipFrames -File $recorded.file -Count $frameCount -RecordSize $recorded.record_size -OutFolder $Command.out_dir -FileStem $fileStem -MaxLongEdge ([int]$Command.max_edge_px) -Deadline $framesDeadline
    }
    return [ordered]@{
        path      = $recorded.file.Path
        seconds   = $recorded.seconds
        capture_s = $captureSeconds
        frames    = $frames
    }
}

function Invoke-CcProbe {
    $deadline = (Get-Date).AddSeconds(10)
    $devices = Get-CcCameras -Deadline $deadline
    $names = @($devices | ForEach-Object { $_.Name })
    $present = $null -ne ($devices | Where-Object { $_.Name -eq $DeviceName -and $_.IsEnabled } | Select-Object -First 1)
    return [ordered]@{ present = $present; names = $names }
}

function Invoke-CcCommand {
    param($Command)
    $id = $Command.id
    switch ($Command.command) {
        'ping' {
            Write-CcEvent ([ordered]@{ event = 'pong'; id = $id })
        }
        'probe' {
            try {
                $probe = Invoke-CcProbe
                Write-CcEvent ([ordered]@{ event = 'probed'; id = $id; present = $probe.present; names = $probe.names })
            } catch {
                $failure = ConvertTo-CcFailure -Exception $_.Exception -Step 'Probe'
                Write-CcEvent ([ordered]@{ event = 'error'; id = $id; message = $failure.Message })
            }
        }
        { $_ -in 'snapshot', 'clip' } {
            try {
                if ($Command.command -eq 'snapshot') {
                    $result = Invoke-CcSnapshot -Command $Command
                } else {
                    $result = Invoke-CcClip -Command $Command
                }
                Write-CcEvent ([ordered]@{ event = 'done'; id = $id; result = $result })
            } catch {
                $failure = ConvertTo-CcFailure -Exception $_.Exception -Step $Command.command
                Write-CcEvent ([ordered]@{ event = 'failed'; id = $id; code = $failure.Data['cc_code']; message = $failure.Message; hresult = $failure.Data['cc_hresult'] })
            }
        }
        default {
            Write-CcEvent ([ordered]@{ event = 'error'; id = $id; message = "unknown command: $($Command.command)" })
        }
    }
}

Write-CcEvent ([ordered]@{ event = 'ready'; id = $null })
while ($null -ne ($line = $script:CcReader.ReadLine())) {
    try {
        $command = $line | ConvertFrom-Json
    } catch {
        Write-CcEvent ([ordered]@{ event = 'error'; id = $null; message = "not JSON: $line" })
        continue
    }
    Invoke-CcCommand -Command $command
}
