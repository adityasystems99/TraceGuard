<#
Dependency-free tests for scripts/provision-prod-secrets.ps1.
Needs no cluster, network or prompts. Runs on Windows PowerShell 5.1 and pwsh 7.
  powershell -NoProfile -ExecutionPolicy Bypass -File tests\powershell\Test-ProvisionSecrets.ps1
  pwsh -NoProfile -File tests/powershell/Test-ProvisionSecrets.ps1
Exits 1 if any test fails.
#>
$ErrorActionPreference = "Stop"

$scriptPath = Join-Path $PSScriptRoot "../../scripts/provision-prod-secrets.ps1"
. $scriptPath

$script:Failures = 0

function Invoke-Test {
    param([string]$Name, [scriptblock]$Body)
    try {
        & $Body
        Write-Host "PASS  $Name"
    }
    catch {
        $script:Failures++
        Write-Host "FAIL  $Name :: $($_.Exception.Message)"
    }
}

function Assert-True {
    param($Condition, [string]$Message)
    if (-not $Condition) { throw "Assertion failed: $Message" }
}

function Get-ThrownMessage {
    # Runs the block and returns the exception message; fails if nothing was thrown.
    param([scriptblock]$Body)
    try { & $Body } catch { return $_.Exception.Message }
    throw "Assertion failed: expected an exception"
}

# --- local target refusal -------------------------------------------------

Invoke-Test "refuses local context and cluster names" {
    foreach ($name in @("kind-traceguard", "kind-private-relay", "docker-desktop", "minikube",
            "rancher-desktop", "k3d-dev", "colima", "colima-dev", "orbstack", "KIND-upper")) {
        Assert-True (Test-LocalClusterTarget -ContextName $name) "context '$name' must be refused"
        Assert-True (Test-LocalClusterTarget -ContextName "prod-eu" -ClusterName $name) "cluster '$name' must be refused"
    }
}

Invoke-Test "refuses local API servers" {
    foreach ($server in @("https://localhost:6443", "https://127.0.0.1:6443", "https://127.10.20.30",
            "https://[::1]:6443", "https://0.0.0.0:6443", "https://host.docker.internal:6443",
            "https://kubernetes.docker.internal:6443", "https://api.localhost", "https://LOCALHOST",
            "https://[::ffff:127.0.0.1]:6443", "localhost:6443", "not a url",
            "https://gateway.docker.internal:6443", "https://k8s.orb.local", "https://kind-control-plane:6443",
            "https://dev-control-plane:6443", "https://169.254.1.1:6443", "https://[fe80::1]:6443")) {
        Assert-True (Test-LocalClusterTarget -ContextName "prod-eu" -Server $server) "server '$server' must be refused"
    }
}

Invoke-Test "accepts a public https API server" {
    Assert-True (-not (Test-LocalClusterTarget -ContextName "prod-eu" -ClusterName "prod-eu-cluster" `
                -Server "https://api.prod.example.com:6443")) "public server must be accepted"
    Assert-True (-not (Test-LocalClusterTarget -ContextName "prod-eu" -Server "https://203.0.113.10:6443")) "public IP must be accepted"
    Assert-True (-not (Test-LocalClusterTarget -ContextName "prod-eu" -Server "https://10.20.30.40:6443")) "private (RFC1918) IP must be accepted"
}

# --- kubeconfig resolution ---------------------------------------------------

$fakeKubeconfig = @'
{
  "clusters": [
    { "name": "prod-eu", "cluster": { "server": "https://wrong.example.invalid:6443" } },
    { "name": "eks-prod-cluster-7", "cluster": { "server": "https://api.prod.example.invalid:6443", "certificate-authority-data": "DATA+OMITTED" } }
  ],
  "contexts": [
    { "name": "prod-eu", "context": { "cluster": "eks-prod-cluster-7", "user": "prod-admin", "namespace": "default" } }
  ],
  "users": [
    { "name": "prod-admin", "user": { "token": "FAKE-TOKEN-NOT-A-SECRET", "client-key-data": "FAKE-KEY" } }
  ]
}
'@ | ConvertFrom-Json

Invoke-Test "Get-ContextServer follows the context to its cluster" {
    $target = Get-ContextServer -Kubeconfig $fakeKubeconfig -ContextName "prod-eu"
    Assert-True ($target.Cluster -ceq "eks-prod-cluster-7") "cluster must come from the context, not the context name"
    Assert-True ($target.Server -ceq "https://api.prod.example.invalid:6443") "server must be the referenced cluster's"
}

Invoke-Test "Get-ContextServer never returns credentials" {
    $target = Get-ContextServer -Kubeconfig $fakeKubeconfig -ContextName "prod-eu"
    $names = @($target.PSObject.Properties | ForEach-Object { $_.Name }) | Sort-Object
    Assert-True (($names -join ",") -ceq "Cluster,Context,Server") "only Context, Cluster, Server expected"
    $text = $target | ConvertTo-Json -Compress
    Assert-True (-not $text.Contains("FAKE")) "output must not contain user data"
    Assert-True (-not $text.Contains("prod-admin")) "output must not contain the user name"
}

Invoke-Test "Get-ContextServer rejects unknown contexts" {
    [void](Get-ThrownMessage { Get-ContextServer -Kubeconfig $fakeKubeconfig -ContextName "Prod-EU" })
    [void](Get-ThrownMessage { Get-ContextServer -Kubeconfig $fakeKubeconfig -ContextName "missing" })
}

# --- PostgreSQL URL ----------------------------------------------------------

$fakePassword = "S3cr3t-Not-Real"

Invoke-Test "accepts sslmode=verify-full and verify-ca" {
    Assert-True (Test-PostgresTlsUrl -Url "postgresql://app:$fakePassword@db.example.invalid:5432/traceguard?sslmode=verify-full") "verify-full"
    Assert-True (Test-PostgresTlsUrl -Url "postgres://app:$fakePassword@db.example.invalid/traceguard?connect_timeout=5&sslmode=verify-ca") "verify-ca"
    Assert-True (Test-PostgresTlsUrl -Url "postgresql://app:p%40ss@[2001:db8::1]:5432/db?sslmode=verify-full") "IPv6 host"
    Assert-True (Test-PostgresTlsUrl -Url "postgresql://app:$fakePassword@db.example.invalid/db?%73slmode=verify%2Dfull") "encoded verify-full"
}

Invoke-Test "rejects weak or missing sslmode, bad scheme, missing host; messages hide the value" {
    $bad = @(
        "postgresql://app:$fakePassword@db.example.invalid/traceguard?sslmode=require",
        "postgresql://app:$fakePassword@db.example.invalid/traceguard?sslmode=prefer",
        "postgresql://app:$fakePassword@db.example.invalid/traceguard?sslmode=disable",
        "postgresql://app:$fakePassword@db.example.invalid/traceguard?sslmode=allow",
        "postgresql://app:$fakePassword@db.example.invalid/traceguard",
        "postgresql://app:$fakePassword@db.example.invalid/traceguard?sslmode=verify-fullx",
        "postgresql://app:$fakePassword@db.example.invalid/db?sslmode=verify-full&sslmode=disable",
        "postgresql://app:$fakePassword@db.example.invalid/db?sslmode=verify-full&%73slmode=disable",
        "postgresql://app:$fakePassword@db.example.invalid/db?sslmode=verify-full&%73%73%6c%6d%6f%64%65=disable",
        "postgresql://app:$fakePassword@db.example.invalid/db?sslmode=verify-full&ssl%6Dode=disable",
        "postgresql://app:$fakePassword@db.example.invalid/db?sslmode=%64isable",
        "POSTGRESQL://app:$fakePassword@db.example.invalid/traceguard?sslmode=verify-full",
        "Postgres://app:$fakePassword@db.example.invalid/traceguard?sslmode=verify-full",
        "mysql://app:$fakePassword@db.example.invalid/traceguard?sslmode=verify-full",
        "postgresql://app:$fakePassword@/traceguard?sslmode=verify-full",
        ""
    )
    foreach ($url in $bad) {
        $message = Get-ThrownMessage { Test-PostgresTlsUrl -Url $url }
        Assert-True (-not $message.Contains($fakePassword)) "message must not contain the password"
        Assert-True (-not $message.Contains("db.example.invalid")) "message must not contain the host"
        if ($url) { Assert-True (-not $message.Contains($url)) "message must not contain the URL" }
    }
}

# --- files: PEM checks, restricted dir, wipe ---------------------------------

$isWindowsHost = ([System.Environment]::OSVersion.Platform -eq [System.PlatformID]::Win32NT)
$workRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("tg-provision-test-" + [Guid]::NewGuid().ToString("N"))
[void][System.IO.Directory]::CreateDirectory($workRoot)
$utf8 = New-Object System.Text.UTF8Encoding($false)

try {
    $certFile = Join-Path $workRoot "dummy.crt"
    $keyFile = Join-Path $workRoot "dummy.key"
    $junkFile = Join-Path $workRoot "junk.txt"
    [System.IO.File]::WriteAllText($certFile, "-----BEGIN CERTIFICATE-----`nZHVtbXk=`n-----END CERTIFICATE-----`n", $utf8)
    [System.IO.File]::WriteAllText($keyFile, "-----BEGIN PRIVATE KEY-----`nZHVtbXk=`n-----END PRIVATE KEY-----`n", $utf8)
    [System.IO.File]::WriteAllText($junkFile, "not a pem file", $utf8)

    Invoke-Test "PEM certificate and private key checks" {
        Assert-True ((Test-PemFile -Path $certFile -Kind Certificate) -eq (Resolve-Path -LiteralPath $certFile).ProviderPath) "certificate accepted"
        Assert-True (Test-PemFile -Path $keyFile -Kind PrivateKey) "private key accepted"
        $rsaKey = Join-Path $workRoot "rsa.key"
        [System.IO.File]::WriteAllText($rsaKey, "-----BEGIN RSA PRIVATE KEY-----`nZHVtbXk=`n-----END RSA PRIVATE KEY-----`n", $utf8)
        Assert-True (Test-PemFile -Path $rsaKey -Kind PrivateKey) "RSA private key accepted"
        $message = Get-ThrownMessage { Test-PemFile -Path $junkFile -Kind Certificate -Label "Kafka CA file" }
        Assert-True ($message.Contains("Kafka CA file") -and -not $message.Contains("not a pem")) "label shown, content hidden"
        [void](Get-ThrownMessage { Test-PemFile -Path $certFile -Kind PrivateKey })
        [void](Get-ThrownMessage { Test-PemFile -Path $keyFile -Kind Certificate })
        [void](Get-ThrownMessage { Test-PemFile -Path (Join-Path $workRoot "missing.pem") -Kind Certificate })
    }

    Invoke-Test "New-RestrictedDirectory grants only the current user" {
        $dir = New-RestrictedDirectory -Parent $workRoot
        try {
            Assert-True (Test-Path -LiteralPath $dir -PathType Container) "directory exists"
            if ($isWindowsHost) {
                $acl = Get-Acl -LiteralPath $dir
                $userSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
                $rules = @($acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier]))
                Assert-True $acl.AreAccessRulesProtected "inheritance must be protected"
                Assert-True ($rules.Count -eq 1) "exactly one rule expected, got $($rules.Count)"
                Assert-True ($rules[0].IdentityReference -eq $userSid) "rule must be for the current user"
                Assert-True ($rules[0].AccessControlType -eq "Allow") "rule must be Allow"
                Assert-True (-not $rules[0].IsInherited) "rule must be explicit"
            }
            else {
                Assert-True ([int](Get-Item -LiteralPath $dir).UnixFileMode -eq 448) "mode must be 0700"
            }
            Assert-True (Test-RestrictedDirectory -Path $dir) "verification passes"
        }
        finally {
            Remove-SensitiveDirectory -Path $dir
        }
    }

    Invoke-Test "Test-RestrictedDirectory rejects an ordinary directory" {
        $plainDir = Join-Path $workRoot "ordinary"
        [void][System.IO.Directory]::CreateDirectory($plainDir)
        if (-not $isWindowsHost) { & chmod 755 $plainDir }
        [void](Get-ThrownMessage { Test-RestrictedDirectory -Path $plainDir })
    }

    Invoke-Test "Invoke-ZeroFill overwrites with zeros of the same length" {
        $file = Join-Path $workRoot "zero-me"
        [System.IO.File]::WriteAllText($file, "fake-secret-value-0123456789", $utf8)
        $before = (Get-Item -LiteralPath $file).Length
        Invoke-ZeroFill -Path $file
        $bytes = [System.IO.File]::ReadAllBytes($file)
        Assert-True ($bytes.Length -eq $before) "length kept"
        Assert-True (@($bytes | Where-Object { $_ -ne 0 }).Count -eq 0) "all bytes are zero"
    }

    Invoke-Test "Remove-SensitiveDirectory wipes and deletes files and subfolders" {
        $dir = New-RestrictedDirectory -Parent $workRoot
        [System.IO.File]::WriteAllText((Join-Path $dir "kafka-password"), "fake", $utf8)
        $sub = Join-Path $dir "docker"
        [void][System.IO.Directory]::CreateDirectory($sub)
        [System.IO.File]::WriteAllText((Join-Path $sub "config.json"), "{}", $utf8)
        Remove-SensitiveDirectory -Path $dir
        Assert-True (-not (Test-Path -LiteralPath $dir)) "directory removed"
        Remove-SensitiveDirectory -Path $dir  # a second call is a no-op
    }

    # --- manifests (kubectl client-side only) -----------------------------------

    if (Get-Command kubectl -ErrorAction SilentlyContinue) {
        $savedKubeconfig = $env:KUBECONFIG
        $env:KUBECONFIG = Join-Path $workRoot "no-such-kubeconfig"  # prove no cluster is needed
        try {
            $userFile = Join-Path $workRoot "username"
            $passFile = Join-Path $workRoot "password"
            $dockerFile = Join-Path $workRoot "config.json"
            [System.IO.File]::WriteAllText($userFile, "dummy-user", $utf8)
            [System.IO.File]::WriteAllText($passFile, "dummy-pass", $utf8)
            [System.IO.File]::WriteAllText($dockerFile, '{"auths":{"registry.example.invalid":{"auth":"ZHVtbXk6ZHVtbXk="}}}', $utf8)

            Invoke-Test "New-SecretManifest builds an Opaque Secret offline" {
                $manifest = New-SecretManifest -Name "traceguard-kafka" -Namespace "traceguard-test" `
                    -Files ([ordered]@{ username = $userFile; password = $passFile })
                $summary = Get-SecretManifestSummary -Manifest $manifest
                Assert-True ($summary.Name -ceq "traceguard-kafka") "name, got '$($summary.Name)'"
                Assert-True ($summary.Type -ceq "Opaque") "type, got '$($summary.Type)'"
                Assert-True ((@($summary.Keys | Sort-Object) -join ",") -ceq "password,username") "keys, got '$($summary.Keys -join ",")'"
                Assert-True ($manifest -match "(?m)^  namespace: traceguard-test$") "namespace set"
            }

            Invoke-Test "New-SecretManifest builds a dockerconfigjson Secret offline" {
                $manifest = New-SecretManifest -Name "traceguard-registry" -Namespace "traceguard-test" `
                    -SecretType "kubernetes.io/dockerconfigjson" -Files ([ordered]@{ ".dockerconfigjson" = $dockerFile })
                $summary = Get-SecretManifestSummary -Manifest $manifest
                Assert-True ($summary.Name -ceq "traceguard-registry") "name"
                Assert-True ($summary.Type -ceq "kubernetes.io/dockerconfigjson") "type, got '$($summary.Type)'"
                Assert-True (($summary.Keys -join ",") -ceq ".dockerconfigjson") "keys, got '$($summary.Keys -join ",")'"
            }

            Invoke-Test "New-SecretManifest reports a failed build without values" {
                $message = Get-ThrownMessage {
                    New-SecretManifest -Name "traceguard-kafka-ca" -Namespace "traceguard-test" `
                        -Files ([ordered]@{ "ca.crt" = (Join-Path $workRoot "missing.crt") })
                }
                Assert-True ($message.Contains("traceguard-kafka-ca")) "message names the Secret"
            }
        }
        finally {
            $env:KUBECONFIG = $savedKubeconfig
        }
    }
    else {
        Write-Host "SKIP  New-SecretManifest tests: kubectl is not on PATH"
    }
}
finally {
    Remove-Item -LiteralPath $workRoot -Recurse -Force -ErrorAction SilentlyContinue
}

if ($script:Failures -gt 0) {
    Write-Host "$($script:Failures) test(s) FAILED"
    exit 1
}
Write-Host "All tests passed"
exit 0
