# Dify knowledge-base PDF uploader (no secrets stored; reads DIFY_DATASET_API_KEY from env)
# Usage:
#   $env:DIFY_DATASET_API_KEY="dataset-xxx"
#   .\upload_knowledge_pdf.ps1 -DatasetId "<uuid>" -FilePath "C:\path\to.pdf" -DocName "display-name"
# Requires Windows PowerShell 5.1 built-in Invoke-WebRequest only.
param(
    [Parameter(Mandatory=$true)][string]$DatasetId,
    [Parameter(Mandatory=$true)][string]$FilePath,
    [string]$DocName = '',
    [string]$BaseUrl = 'http://192.168.1.245:8080'
)

$key = $env:DIFY_DATASET_API_KEY
if (-not $key) { Write-Output 'ERROR: set env DIFY_DATASET_API_KEY first'; exit 1 }
if (-not (Test-Path $FilePath)) { Write-Output "ERROR: file not found $FilePath"; exit 1 }

$name = if ($DocName) { $DocName } else { [System.IO.Path]::GetFileName($FilePath) }
$boundary = '----wb' + [guid]::NewGuid().ToString('N')
$enc = [System.Text.Encoding]::UTF8
$dataJson = '{"indexing_technique":"high_quality","doc_language":"Chinese","process_rule":{"mode":"automatic"}}'

$ms = New-Object System.IO.MemoryStream
$p1 = $enc.GetBytes("--$boundary`r`nContent-Disposition: form-data; name=`"file`"; filename=`"$name`"`r`nContent-Type: application/pdf`r`n`r`n")
$ms.Write($p1, 0, $p1.Length)
$fb = [System.IO.File]::ReadAllBytes($FilePath)
$ms.Write($fb, 0, $fb.Length)
$p2 = $enc.GetBytes("`r`n--$boundary`r`nContent-Disposition: form-data; name=`"data`"`r`n`r`n$dataJson`r`n--$boundary--`r`n")
$ms.Write($p2, 0, $p2.Length)
$body = $ms.ToArray()
$ms.Dispose()

$h = @{ 'Authorization' = "Bearer $key"; 'Content-Type' = "multipart/form-data; boundary=$boundary" }
$uri = "$BaseUrl/v1/datasets/$DatasetId/document/create-by-file"
try {
    $r = Invoke-WebRequest -Uri $uri -Method POST -Headers $h -Body $body -TimeoutSec 300 -UseBasicParsing
    $j = $r.Content | ConvertFrom-Json
    Write-Output ("OK name=$name batch=" + $j.batch + " doc_id=" + $j.document.id + " status=" + $j.document.indexing_status)
} catch {
    Write-Output ("FAIL name=$name " + $_.Exception.Message)
    if ($_.Exception.Response) {
        Write-Output ("HTTP=" + [int]$_.Exception.Response.StatusCode)
        try { $reader = New-Object System.IO.StreamReader($_.Exception.Response.GetResponseStream()); Write-Output $reader.ReadToEnd() } catch {}
    }
    exit 2
}
