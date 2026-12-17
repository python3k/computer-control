param([string]$WorkerPath, [string]$OutFolder)
$ErrorActionPreference = 'Stop'
. $WorkerPath | Out-Null
$null = [Windows.Media.Transcoding.TranscodeFailureReason, Windows.Media.Transcoding, ContentType = WindowsRuntime]

function New-RedThenBlueMp4 {
    param([string]$Folder, [datetime]$Deadline)
    $composition = New-Object Windows.Media.Editing.MediaComposition
    $clipCollectionType = [System.Collections.Generic.ICollection[Windows.Media.Editing.MediaClip]]
    $addClip = $clipCollectionType.GetMethod('Add')
    $red = [Windows.UI.Color]::FromArgb(255, 220, 30, 30)
    $blue = [Windows.UI.Color]::FromArgb(255, 30, 30, 220)
    $redClip = [Windows.Media.Editing.MediaClip]::CreateFromColor($red, [TimeSpan]::FromSeconds(1))
    $blueClip = [Windows.Media.Editing.MediaClip]::CreateFromColor($blue, [TimeSpan]::FromSeconds(1))
    $null = $addClip.Invoke($composition.Clips, @($redClip))
    $null = $addClip.Invoke($composition.Clips, @($blueClip))
    $folderOperation = [Windows.Storage.StorageFolder]::GetFolderFromPathAsync($Folder)
    $storageFolder = Wait-CcOperation -Operation $folderOperation -ResultType ([Windows.Storage.StorageFolder]) -Deadline $Deadline -Step 'Opening the test folder'
    $replaceExisting = [Windows.Storage.CreationCollisionOption]::ReplaceExisting
    $fileOperation = $storageFolder.CreateFileAsync('red_then_blue.mp4', $replaceExisting)
    $file = Wait-CcOperation -Operation $fileOperation -ResultType ([Windows.Storage.StorageFile]) -Deadline $Deadline -Step 'Creating the test MP4'
    $encodingProfile = [Windows.Media.MediaProperties.MediaEncodingProfile]::CreateMp4([Windows.Media.MediaProperties.VideoEncodingQuality]::Vga)
    $encodingProfile.Audio = $null
    $fastTrimming = [Windows.Media.Editing.MediaTrimmingPreference]::Fast
    $renderOperation = $composition.RenderToFileAsync($file, $fastTrimming, $encodingProfile)
    $asTaskWithProgress = [System.WindowsRuntimeSystemExtensions].GetMethods() |
        Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperationWithProgress`2' } |
        Select-Object -First 1
    $asRenderTask = $asTaskWithProgress.MakeGenericMethod([Windows.Media.Transcoding.TranscodeFailureReason], [double])
    $renderTask = $asRenderTask.Invoke($null, @($renderOperation))
    Wait-CcTask -Task $renderTask -Deadline $Deadline -Step 'Rendering the test MP4'
    return $file
}

function Get-CentreColour {
    param([string]$Path)
    $bitmap = New-Object System.Drawing.Bitmap $Path
    try {
        $centre = $bitmap.GetPixel([int]($bitmap.Width / 2), [int]($bitmap.Height / 2))
        return @($centre.R, $centre.G, $centre.B)
    } finally {
        $bitmap.Dispose()
    }
}

$deadline = (Get-Date).AddSeconds(60)
$mp4 = New-RedThenBlueMp4 -Folder $OutFolder -Deadline $deadline
$frames = Save-CcClipFrames -File $mp4 -Count 2 -RecordSize @(640, 480) -OutFolder $OutFolder -FileStem 'harness' -MaxLongEdge 320 -Deadline $deadline
$report = @()
foreach ($frame in $frames) {
    $centreColour = Get-CentreColour -Path $frame.path
    $report += [ordered]@{ path = $frame.path; at_s = $frame.at_s; width = $frame.width; height = $frame.height; centre_rgb = $centreColour }
}
$json = ConvertTo-Json -InputObject $report -Compress -Depth 4
[Console]::Out.WriteLine($json)
