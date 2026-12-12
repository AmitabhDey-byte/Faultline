param([string]$FaultlineExecutable = 'faultline')

if (-not (Get-Command Invoke-Faultline -ErrorAction SilentlyContinue)) {
    $global:_FaultlineExecutable = $FaultlineExecutable
    function global:Invoke-Faultline {
        $wasSuccessful = $?
        $nativeStatus = $global:LASTEXITCODE
        $entry = Get-History -Count 1
        if ($null -eq $entry -or $entry.CommandLine -match '^\s*(?:fl|wtf|Invoke-Faultline)\s*$') {
            Write-Output 'Faultline has no recent failed command in this session.'
            $global:LASTEXITCODE = $nativeStatus
            return
        }
        $failure = ''
        if ($global:Error.Count -gt 0 -and $global:Error[0].InvocationInfo.HistoryId -eq $entry.Id) {
            $failure = [string]$global:Error[0]
        }
        if ($wasSuccessful -and -not $failure) {
            $global:LASTEXITCODE = $nativeStatus
            Write-Output 'Faultline did not observe a failure for the previous command.'
            return
        }
        $exitStatus = if (-not $failure -and $nativeStatus -gt 0 -and $nativeStatus -le 255) { $nativeStatus } else { 1 }
        try {
            $OutputEncoding = New-Object System.Text.UTF8Encoding($false)
            @{ command = $entry.CommandLine; stderr = $failure } | ConvertTo-Json -Compress |
                & $global:_FaultlineExecutable _hook $exitStatus --manual --record
        } finally {
            $global:LASTEXITCODE = $nativeStatus
        }
    }
}
foreach ($shortcut in @('fl', 'wtf')) {
    if (-not (Get-Command $shortcut -ErrorAction SilentlyContinue)) {
        Set-Alias -Name $shortcut -Value Invoke-Faultline -Scope Global
    }
}
