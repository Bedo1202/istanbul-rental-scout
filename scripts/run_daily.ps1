# Istanbul Rental Scout - günlük çalıştırma
#
# 1. emlakjet'i tarar  (src/scrape.py)
# 2. ilanları içeri alır, değerlendirir, yeni ilan varsa rapor dosyası yazar
#    (src/main.py --write-report)
# 3. yeni rapor varsa Windows bildirimi gösterir; tıklayınca rapor açılır
#
# Çıktıların hepsi data\logs\run-YYYY-MM-DD.log dosyasına yazılır.
# Yeni rapor e-posta ile de gönderilir (.env içindeki SMTP ayarları).

$ErrorActionPreference = 'Continue'

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$python = Join-Path $root '.venv\Scripts\python.exe'
$logDir = Join-Path $root 'data\logs'
$reportDir = Join-Path $root 'data\reports'
$log = Join-Path $logDir ("run-{0}.log" -f (Get-Date -Format 'yyyy-MM-dd'))
$start = Get-Date

New-Item -ItemType Directory -Force -Path $logDir | Out-Null

$env:PYTHONIOENCODING = 'utf-8'


function Write-RunLog([string]$message) {
    $line = "[{0}] {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $message
    Add-Content -Path $log -Value $line -Encoding UTF8
}


function Invoke-Python([string]$arguments) {
    # cmd redirection appends Python's UTF-8 output byte for byte.
    & cmd.exe /d /c "`"$python`" $arguments >> `"$log`" 2>&1"
    return $LASTEXITCODE
}


function Wait-Network([string]$hostName, [int]$timeoutMinutes) {
    # After the computer wakes up the task can start before the network is
    # ready. Wait until the site's address resolves and port 443 accepts a
    # connection (no HTTP request is sent).
    $deadline = (Get-Date).AddMinutes($timeoutMinutes)
    $waited = $false
    while ($true) {
        $client = New-Object System.Net.Sockets.TcpClient
        try {
            if ($client.ConnectAsync($hostName, 443).Wait(5000) -and $client.Connected) {
                if ($waited) { Write-RunLog "Ağ hazır: $hostName" }
                return $true
            }
        }
        catch { }
        finally { $client.Dispose() }

        if ((Get-Date) -ge $deadline) { return $false }
        if (-not $waited) {
            Write-RunLog "Ağ henüz hazır değil; en çok $timeoutMinutes dakika bekleniyor..."
            $waited = $true
        }
        Start-Sleep -Seconds 20
    }
}


function Test-NetworkStop([int]$fromLine) {
    # True when the scraper's output since $fromLine says it stopped on a
    # network error (not on a 403/429/captcha, which must not be retried).
    $lines = @(Get-Content -Path $log -Encoding UTF8) | Select-Object -Skip $fromLine
    return [bool]($lines | Where-Object { $_ -like 'STOPPED: Network error*' })
}


function Show-Toast([string]$title, [string]$text, [string]$openPath) {
    try {
        [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
        [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null

        $esc = [System.Security.SecurityElement]
        $launch = ([System.Uri]$openPath).AbsoluteUri

        $xml = @"
<toast activationType="protocol" launch="$($esc::Escape($launch))">
  <visual>
    <binding template="ToastGeneric">
      <text>$($esc::Escape($title))</text>
      <text>$($esc::Escape($text))</text>
    </binding>
  </visual>
</toast>
"@
        $document = New-Object Windows.Data.Xml.Dom.XmlDocument
        $document.LoadXml($xml)
        $toast = New-Object Windows.UI.Notifications.ToastNotification $document

        # Shown under the Windows PowerShell name.
        $appId = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
        [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast)
    }
    catch {
        Write-RunLog "Bildirim gösterilemedi: $($_.Exception.Message)"
    }
}


Write-RunLog '=== Günlük çalıştırma başladı ==='

if (-not (Test-Path $python)) {
    Write-RunLog "Python bulunamadı: $python"
    Show-Toast 'Rental Scout: hata' 'Python sanal ortamı bulunamadı. Günlüğe bakın.' $log
    exit 1
}

# 1. Tarama. Site bizi durdurursa (çıkış kodu 1) yine de devam edilir:
#    o ana kadar toplananlar ve mevcut ilanlar değerlendirilir.
#    Ağ hatasında (site engeli değil) 2 kez daha denenir.
if (-not (Wait-Network 'www.emlakjet.com' 10)) {
    Write-RunLog 'Ağ 10 dakikada hazır olmadı; yine de deneniyor.'
}

$scrapeCode = 1
for ($attempt = 1; $attempt -le 3; $attempt++) {
    $logStart = @(Get-Content -Path $log -Encoding UTF8).Count
    $scrapeCode = Invoke-Python 'src\scrape.py emlakjet --max-details 60'
    Write-RunLog "scrape.py çıkış kodu: $scrapeCode (deneme $attempt)"

    if ($scrapeCode -eq 0 -or -not (Test-NetworkStop $logStart) -or $attempt -eq 3) { break }

    Write-RunLog 'Ağ hatası; 2 dakika sonra tekrar denenecek.'
    Start-Sleep -Seconds 120
    Wait-Network 'www.emlakjet.com' 5 | Out-Null
}

# 2. İçeri alma, değerlendirme, rapor dosyası ve e-posta
#    Çıkış kodu 3: rapor yazıldı ama e-posta gönderilemedi
#    (ilanlar yarın tekrar denenir).
$mainCode = Invoke-Python 'src\main.py --write-report --send-email'
Write-RunLog "main.py çıkış kodu: $mainCode"

# 3. Bildirim
$newReport = Get-ChildItem -Path $reportDir -Filter 'rapor-*.txt' -ErrorAction SilentlyContinue |
    Where-Object { $_.LastWriteTime -ge $start } |
    Sort-Object LastWriteTime |
    Select-Object -Last 1

if ($mainCode -eq 3) {
    Show-Toast 'Rental Scout: e-posta gönderilemedi' 'Rapor dosyaya yazıldı; e-posta yarın tekrar denenecek. Günlüğe bakın.' $log
}
elseif ($mainCode -ne 0) {
    Show-Toast 'Rental Scout: hata' 'Değerlendirme başarısız oldu. Günlüğe bakın.' $log
}

if (($mainCode -eq 0 -or $mainCode -eq 3) -and $newReport) {
    $summary = Get-Content -Path $newReport.FullName -Encoding UTF8 -TotalCount 1

    # The HTML version has clickable links; fall back to the text file.
    $openPath = [System.IO.Path]::ChangeExtension($newReport.FullName, '.html')
    if (-not (Test-Path $openPath)) { $openPath = $newReport.FullName }

    Show-Toast 'Yeni kiralık ilan' $summary $openPath
}

if ($scrapeCode -ne 0) {
    Show-Toast 'Rental Scout: tarama durdu' 'emlakjet taramayı durdurdu (engel veya hata). Günlüğe bakın.' $log
}

# 60 günden eski günlükleri sil (raporlar saklanır)
Get-ChildItem -Path $logDir -Filter 'run-*.log' |
    Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-60) } |
    Remove-Item -Force

Write-RunLog '=== Günlük çalıştırma bitti ==='

if ($mainCode -ne 0) { exit $mainCode }
exit $scrapeCode
