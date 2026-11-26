param([Parameter(Mandatory=$true)][string]$ReceiverPath)
$ErrorActionPreference = 'Stop'
$receiverFile = Get-Item -LiteralPath $ReceiverPath
if ($receiverFile.Name -ne 'iPhoneMirror.WirelessHost.exe' -or $receiverFile.PSIsContainer) {
    throw 'ReceiverPath must point to the copied iPhoneMirror.WirelessHost.exe.'
}
$taskSha = [System.Security.Cryptography.SHA256]::Create()
$taskBytes = [Text.Encoding]::UTF8.GetBytes($receiverFile.FullName.ToLowerInvariant())
$taskHash = [Convert]::ToHexString($taskSha.ComputeHash($taskBytes)).Substring(0,12)
$taskSha.Dispose()
foreach ($taskProtocol in @('TCP','UDP')) {
    $taskRuleName = "ControllerMapping-AirPlay-$taskHash-$taskProtocol"
    if (-not (Get-NetFirewallRule -Name $taskRuleName -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -Name $taskRuleName -DisplayName "Controller Mapping AirPlay ($taskProtocol)" `
            -Direction Inbound -Action Allow -Profile Private,Public -Protocol $taskProtocol `
            -Program $receiverFile.FullName -RemoteAddress LocalSubnet | Out-Null
    }
    Get-NetFirewallRule -Name $taskRuleName | Select-Object Name,Enabled,Profile,Direction,Action
}
