param(
    [string]$OutDir = (Join-Path $PSScriptRoot "data")
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Speech

$sentences = @{
    "quick-brown-fox.wav" = "The quick brown fox jumps over the lazy dog."
}

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)

foreach ($name in $sentences.Keys) {
    $path = Join-Path $OutDir $name
    $voice = New-Object System.Speech.Synthesis.SpeechSynthesizer
    $voice.SetOutputToWaveFile($path, $format)
    $voice.Speak($sentences[$name])
    $voice.SetOutputToNull()
    $voice.Dispose()
    Write-Output "wrote $path"
}
