# set_groq_key.ps1
# Store a Groq API key in the current Windows user environment.
# The key is never echoed, logged, or written into Vex\'s app files.
# After this, Quit Vex from his menu and launch him again.

$secure = Read-Host -AsSecureString "Paste your Groq API key (input hidden)"
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try {
    $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
}
finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) | Out-Null
}

if ([string]::IsNullOrWhiteSpace($plain)) {
    Write-Host "No key entered. Nothing was saved."
    exit 1
}

[Environment]::SetEnvironmentVariable("GROQ_API_KEY", $plain, "User")
$plain = $null
$secure = $null
[GC]::Collect()

Write-Host "Saved to your user environment."
Write-Host "Quit Vex from his menu, then start him again (or sign out and back in) so he can use the cloud brain."
