# Günlük görevi Windows Görev Zamanlayıcı'ya kaydeder (veya kaldırır).
#
#   powershell -ExecutionPolicy Bypass -File scripts\install_schedule.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\install_schedule.ps1 -Time 09:00
#   powershell -ExecutionPolicy Bypass -File scripts\install_schedule.ps1 -Remove
#
# Görev yalnızca siz oturum açmışken çalışır (bildirim gösterebilmek için).
# Bilgisayar saatinde kapalıysa açıldığında ilk fırsatta çalışır.

param(
    [string]$Time = '20:00',
    [switch]$Remove
)

$ErrorActionPreference = 'Stop'

$taskName = 'IstanbulRentalScout'

if ($Remove) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    Write-Output "Görev kaldırıldı: $taskName"
    exit 0
}

$root = Split-Path -Parent $PSScriptRoot
$runner = Join-Path $PSScriptRoot 'run_daily.ps1'

$action = New-ScheduledTaskAction `
    -Execute 'powershell.exe' `
    -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$runner`"" `
    -WorkingDirectory $root

$trigger = New-ScheduledTaskTrigger -Daily -At $Time

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -RunOnlyIfNetworkAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30)

Register-ScheduledTask `
    -TaskName $taskName `
    -Description 'Istanbul Rental Scout: emlakjet taraması ve günlük rapor' `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Force | Out-Null

$task = Get-ScheduledTask -TaskName $taskName
$info = $task | Get-ScheduledTaskInfo

Write-Output "Görev kaydedildi: $taskName"
Write-Output "Her gün saat $Time"
Write-Output "Sonraki çalışma: $($info.NextRunTime)"
