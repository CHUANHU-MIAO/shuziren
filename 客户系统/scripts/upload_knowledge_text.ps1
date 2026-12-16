# Dify knowledge-base text uploader (no secrets stored; reads DIFY_DATASET_API_KEY from env)
# For large/scanned PDFs whose text was extracted offline. Use create-by-text API.
# Usage:
#   $env:DIFY_DATASET_API_KEY="dataset-xxx"
#   .\upload_knowledge_text.ps1 -DatasetId "<uuid>" -TextFile "C:\path\doc.txt" -DocName "display-name"
param(
    [Parameter(Mandatory=$true)][string]$DatasetId,
    [Parameter(Mandatory=$true)][string]$TextFile,
    [Parameter(Mandatory=$true)][string]$DocName,
    [string]$BaseUrl = 'http://192.168.1.245:8080'
)

$key = $env:DIFY_DATASET_API_KEY
if (-not $key) { Write-Output 'ERROR: set env DIFY_DATASET_API_KEY first'; exit 1 }
if (-not (Test-Path $TextFile)) { Write-Output "ERROR: file not found $TextFile"; exit 1 }

$text = [System.IO.File]::ReadAllText($TextFile, [System.Text.Encoding]::UTF8)
$data = @{
    name = $DocName
    text = $text
    indexing_technique = 'high_quality'
    doc_language = 'Chinese'
    process_rule = @{ mode = 'automatic' }
}
$body = $data | ConvertTo-Json -Depth 8 -Compress
$h = @{ 'Authorization' = "Bearer $key"; 'Content-Type' = 'application/json' }
$uri = "$BaseUrl/v1/datasets/$DatasetId/document/create-by-text"
try {
    $r = Invoke-WebRequest -Uri $uri -Method POST -Headers $h -Body ([System.Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec 300 -UseBasicParsing
    $j = $r.Content | ConvertFrom-Json
    Write-Output ("OK name=$DocName batch=" + $j.batch + " doc_id=" + $j.document.id + " status=" + $j.document.indexing_status)
} catch {
    Write-Output ("FAIL name=$DocName " + $_.Exception.Message)
    if ($_.Exception.Response) {
        Write-Output ("HTTP=" + [int]$_.Exception.Response.StatusCode)
        try { $reader = New-Object System.IO.StreamReader($_.Exception.Response.GetResponseStream()); Write-Output $reader.ReadToEnd() } catch {}
    }
    exit 2
}
