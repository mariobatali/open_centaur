# Opens the Agent Inbox tab (or focuses it) in the desktop Tern window.
# The window half polls for this file every 2 s.
$req = Join-Path $env:LOCALAPPDATA 'Tern\plugin-data\inbox\open-request'
New-Item -ItemType File -Force -Path $req | Out-Null
Write-Host 'Inbox requested; it opens within ~2s.'
