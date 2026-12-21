<#
.SYNOPSIS
Creates the TraceGuard production Secrets in a verified, non-local Kubernetes cluster.

.DESCRIPTION
Run it by hand from an interactive console. It:
  1. refuses local/development clusters (kind, minikube, Docker Desktop, loopback servers, ...);
  2. requires the context's API server to equal -ExpectedServer exactly (verify it out-of-band);
  3. shows the target and the Secrets it will create, then asks for the exact context name and 'yes';
  4. reads secret values with hidden prompts into files in a temp directory that only the
     current user can access, builds each Secret with `kubectl create secret --dry-run=client`
     and pipes it straight to `kubectl apply --server-side -f -` (no manifest is ever written
     to disk, and no last-applied-configuration annotation copies the data);
  5. overwrites every temp file with zeros and deletes the directory, even on failure.

-DryRun builds every manifest client-side and prints only the name, type and key names.
It applies nothing, creates no namespace and runs no docker login (traceguard-registry is
built from a dummy auth). It still asks for the Kafka and PostgreSQL values so they are
validated; they stay in the restricted temp directory and are wiped.

The functions can be dot-sourced for tests: `. ./scripts/provision-prod-secrets.ps1`.
Works on Windows PowerShell 5.1 and PowerShell 7.

.EXAMPLE
./scripts/provision-prod-secrets.ps1 -Context prod-eu -ExpectedServer https://api.prod.example.com:6443 -DryRun
#>
[CmdletBinding()]
param(
    # Required at run time; not [Mandatory] so tests can dot-source this file.
    [string]$Context,

    # The API server URL you verified out-of-band. Must equal the context's server exactly.
    [string]$ExpectedServer,

    [string]$Namespace = "traceguard-prod",

    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

# ---------------------------------------------------------------------------
# Target checks
# ---------------------------------------------------------------------------

$script:LocalNamePrefixes = @(
    "kind-", "docker-desktop", "minikube", "rancher-desktop", "k3d-", "colima", "orbstack"
)
$script:LocalHostNames = @(
    "localhost", "host.docker.internal", "kubernetes.docker.internal", "gateway.docker.internal"
)
# Docker Desktop, OrbStack and kind node hostnames (kind get kubeconfig --internal).
# RFC1918 addresses stay accepted: private production API servers use them.
$script:LocalHostSuffixes = @(".localhost", ".docker.internal", ".orb.local", "-control-plane")

function Test-IsWindows {
    return ([System.Environment]::OSVersion.Platform -eq [System.PlatformID]::Win32NT)
}

function Get-LocalTargetReason {
    # Returns a short reason when the target looks local or invalid, otherwise $null.
    param([string]$ContextName, [string]$ClusterName, [string]$Server)

    foreach ($pair in @(@("context", $ContextName), @("cluster", $ClusterName))) {
        $label = $pair[0]
        $name = [string]$pair[1]
        if (-not $name) { continue }
        foreach ($prefix in $script:LocalNamePrefixes) {
            if ($name.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
                return "$label name '$name' matches the local cluster pattern '$prefix'"
            }
        }
    }

    if ($Server) {
        $uri = $null
        if (-not [System.Uri]::TryCreate($Server, [System.UriKind]::Absolute, [ref]$uri) -or
            ($uri.Scheme -ne "https" -and $uri.Scheme -ne "http") -or -not $uri.Host) {
            return "API server is not a valid http(s) URL"
        }
        $hostName = $uri.Host.Trim("[", "]").TrimEnd(".").ToLowerInvariant()
        if ($script:LocalHostNames -contains $hostName) {
            return "API server host '$hostName' is local"
        }
        foreach ($suffix in $script:LocalHostSuffixes) {
            if ($hostName.EndsWith($suffix, [System.StringComparison]::Ordinal)) {
                return "API server host '$hostName' matches the local pattern '*$suffix'"
            }
        }
        $address = $null
        if ([System.Net.IPAddress]::TryParse($hostName, [ref]$address)) {
            if ($address.IsIPv4MappedToIPv6) { $address = $address.MapToIPv4() }
            $bytes = $address.GetAddressBytes()
            $isLinkLocal = $address.IsIPv6LinkLocal -or
                ($bytes.Length -eq 4 -and $bytes[0] -eq 169 -and $bytes[1] -eq 254)
            if ([System.Net.IPAddress]::IsLoopback($address) -or
                $address.Equals([System.Net.IPAddress]::Any) -or
                $address.Equals([System.Net.IPAddress]::IPv6Any) -or $isLinkLocal) {
                return "API server address '$hostName' is loopback, unspecified or link-local"
            }
        }
    }
    return $null
}

function Test-LocalClusterTarget {
    # $true when the context name, cluster name or API server points at a local cluster.
    param([string]$ContextName, [string]$ClusterName, [string]$Server)
    return [bool](Get-LocalTargetReason -ContextName $ContextName -ClusterName $ClusterName -Server $Server)
}

function Get-ContextServer {
    # Resolves the cluster and API server a context points to, from parsed
    # `kubectl config view -o json`. Only reads contexts and clusters; never users.
    param(
        [Parameter(Mandatory = $true)] $Kubeconfig,
        [Parameter(Mandatory = $true)] [string]$ContextName
    )

    $contexts = @($Kubeconfig.contexts | Where-Object { $_.name -ceq $ContextName })
    if ($contexts.Count -ne 1) {
        throw "Context '$ContextName' is not present (exactly once) in the kubeconfig."
    }
    $clusterName = [string]$contexts[0].context.cluster
    if (-not $clusterName) {
        throw "Context '$ContextName' does not name a cluster."
    }
    $clusters = @($Kubeconfig.clusters | Where-Object { $_.name -ceq $clusterName })
    if ($clusters.Count -ne 1) {
        throw "Cluster '$clusterName' (used by context '$ContextName') is not present (exactly once) in the kubeconfig."
    }
    $server = [string]$clusters[0].cluster.server
    if (-not $server) {
        throw "Cluster '$clusterName' has no API server URL."
    }
    return [pscustomobject]@{ Context = $ContextName; Cluster = $clusterName; Server = $server }
}

function Test-InteractiveConsole {
    return ([Environment]::UserInteractive -and -not [Console]::IsInputRedirected)
}

# ---------------------------------------------------------------------------
# Input validation (error messages never contain the checked value)
# ---------------------------------------------------------------------------

function Test-PostgresTlsUrl {
    # Throws when the URL is not a PostgreSQL URL with a host and sslmode=verify-full/verify-ca.
    param([Parameter(Mandatory = $true)] [AllowEmptyString()] [string]$Url)

    # Case-sensitive, like traceguard/agent/db.py (url.startswith(("postgresql://", "postgres://"))).
    $rest = $null
    foreach ($scheme in @("postgresql://", "postgres://")) {
        if ($Url.StartsWith($scheme, [System.StringComparison]::Ordinal)) {
            $rest = $Url.Substring($scheme.Length)
        }
    }
    if ($null -eq $rest) {
        throw "PostgreSQL URL must start with postgresql:// or postgres://."
    }

    $authorityEnd = $rest.IndexOfAny([char[]]@("/", "?", "#"))
    if ($authorityEnd -lt 0) { $authority = $rest } else { $authority = $rest.Substring(0, $authorityEnd) }
    $hostPart = $authority.Substring($authority.LastIndexOf("@") + 1)
    if ($hostPart.StartsWith("[")) {
        $hostName = $hostPart.Split("]")[0].TrimStart("[")
    }
    else {
        $hostName = $hostPart.Split(",")[0].Split(":")[0]
    }
    if (-not $hostName) {
        throw "PostgreSQL URL must include a host."
    }

    $query = ""
    $queryStart = $rest.IndexOf("?")
    if ($queryStart -ge 0) {
        $query = $rest.Substring($queryStart + 1).Split("#")[0]
    }
    # libpq percent-decodes parameter names and values and the last one wins, so decode each
    # pair before comparing (an encoded "%73slmode=disable" must count as sslmode).
    $modes = @()
    foreach ($pair in $query.Split("&")) {
        if (-not $pair) { continue }
        $equals = $pair.IndexOf("=")
        if ($equals -lt 0) { $key = $pair; $value = "" }
        else { $key = $pair.Substring(0, $equals); $value = $pair.Substring($equals + 1) }
        try {
            $key = [System.Uri]::UnescapeDataString($key)
            $value = [System.Uri]::UnescapeDataString($value)
        }
        catch {
            throw "PostgreSQL URL has a malformed query string."
        }
        if ($key -ceq "sslmode") { $modes += $value }
    }
    if ($modes.Count -eq 0) {
        throw "PostgreSQL URL must set sslmode=verify-full or sslmode=verify-ca (sslmode is missing)."
    }
    if ($modes.Count -gt 1) {
        throw "PostgreSQL URL must set sslmode exactly once."
    }
    if ($modes[0] -cne "verify-full" -and $modes[0] -cne "verify-ca") {
        $known = @("disable", "allow", "prefer", "require")
        if ($known -contains $modes[0]) { $found = "sslmode=$($modes[0])" } else { $found = "an unsupported sslmode" }
        throw "PostgreSQL URL must set sslmode=verify-full or sslmode=verify-ca (found $found)."
    }
    return $true
}

function Test-PemFile {
    # Checks that a file exists and holds a PEM certificate or private key. Returns the full path.
    param(
        [Parameter(Mandatory = $true)] [string]$Path,
        [Parameter(Mandatory = $true)] [ValidateSet("Certificate", "PrivateKey")] [string]$Kind,
        [string]$Label = "PEM file"
    )

    if (-not $Path -or -not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "$Label not found."
    }
    $fullPath = (Resolve-Path -LiteralPath $Path).ProviderPath
    $text = [System.IO.File]::ReadAllText($fullPath)
    try {
        if ($Kind -eq "Certificate") {
            if (-not $text.Contains("-----BEGIN CERTIFICATE-----")) {
                throw "$Label does not contain a PEM certificate (-----BEGIN CERTIFICATE-----)."
            }
        }
        elseif ($text -notmatch "-----BEGIN (RSA |EC )?PRIVATE KEY-----") {
            throw "$Label does not contain an unencrypted PEM private key (-----BEGIN [RSA |EC ]PRIVATE KEY-----)."
        }
    }
    finally {
        $text = $null
    }
    return $fullPath
}

function Assert-NamespaceName {
    param([string]$Name)
    if ($Name -cnotmatch "^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$") {
        throw "Namespace '$Name' is not a valid Kubernetes namespace name."
    }
}

# ---------------------------------------------------------------------------
# Restricted temp directory
# ---------------------------------------------------------------------------

function Get-TempRoot {
    if ($env:TEMP -and (Test-Path -LiteralPath $env:TEMP -PathType Container)) { return $env:TEMP }
    return [System.IO.Path]::GetTempPath()
}

function Test-RestrictedDirectory {
    # Throws unless only the current user can access the directory.
    param([Parameter(Mandatory = $true)] [string]$Path)

    if (-not (Test-IsWindows)) {
        $mode = (Get-Item -LiteralPath $Path -Force).UnixFileMode
        if ([int]$mode -ne 448) {  # 0700
            throw "Temp directory permissions are not 0700."
        }
        return $true
    }

    $userSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
    $acl = Get-Acl -LiteralPath $Path
    if (-not $acl.AreAccessRulesProtected) {
        throw "Temp directory ACL still inherits permissions."
    }
    $owner = $acl.GetOwner([System.Security.Principal.SecurityIdentifier])
    if ($owner -ne $userSid -and $owner.Value -ne "S-1-5-32-544") {
        throw "Temp directory is not owned by the current user."
    }
    $rules = @($acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier]))
    if ($rules.Count -ne 1 -or
        $rules[0].AccessControlType -ne [System.Security.AccessControl.AccessControlType]::Allow -or
        $rules[0].IdentityReference -ne $userSid) {
        throw "Temp directory ACL must contain exactly one Allow rule for the current user."
    }
    return $true
}

function New-RestrictedDirectory {
    # Creates a new directory that only the current user can access. The ACL is applied at
    # creation (no window with inherited permissions), then verified.
    param([string]$Parent = (Get-TempRoot))

    $path = Join-Path $Parent ("traceguard-prod-" + [Guid]::NewGuid().ToString("N"))
    if (Test-Path -LiteralPath $path) {
        throw "Temp directory already exists; refusing to reuse it."
    }

    if (Test-IsWindows) {
        $userSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
        $security = New-Object System.Security.AccessControl.DirectorySecurity
        $security.SetAccessRuleProtection($true, $false)
        $security.SetOwner($userSid)
        $inherit = [System.Security.AccessControl.InheritanceFlags]"ContainerInherit, ObjectInherit"
        $rule = New-Object System.Security.AccessControl.FileSystemAccessRule(
            $userSid,
            [System.Security.AccessControl.FileSystemRights]::FullControl,
            $inherit,
            [System.Security.AccessControl.PropagationFlags]::None,
            [System.Security.AccessControl.AccessControlType]::Allow
        )
        $security.AddAccessRule($rule)
        if ($PSVersionTable.PSEdition -eq "Core") {
            [void][System.IO.FileSystemAclExtensions]::Create([System.IO.DirectoryInfo]::new($path), $security)
        }
        else {
            [void][System.IO.Directory]::CreateDirectory($path, $security)
        }
    }
    else {
        $mode = [System.IO.UnixFileMode]"UserRead, UserWrite, UserExecute"
        [void][System.IO.Directory]::CreateDirectory($path, $mode)
    }

    [void](Test-RestrictedDirectory -Path $path)
    return $path
}

function Invoke-ZeroFill {
    # Overwrites a file with zeros of its current length (the file is kept).
    param([Parameter(Mandatory = $true)] [string]$Path)

    $info = New-Object System.IO.FileInfo $Path
    if ($info.IsReadOnly) { $info.IsReadOnly = $false }
    $remaining = $info.Length
    $buffer = New-Object byte[] 65536
    $stream = [System.IO.File]::Open($Path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
    try {
        while ($remaining -gt 0) {
            $count = [int][Math]::Min([long]$buffer.Length, $remaining)
            $stream.Write($buffer, 0, $count)
            $remaining -= $count
        }
        $stream.Flush($true)
    }
    finally {
        $stream.Dispose()
    }
}

function Remove-SensitiveDirectory {
    # Zero-fills and deletes every file, then removes the directory. Links are removed, not followed.
    # Throws one summary error (paths only) after trying every item.
    param([Parameter(Mandatory = $true)] [string]$Path)

    if (-not (Test-Path -LiteralPath $Path)) { return }
    $errors = New-Object System.Collections.Generic.List[string]
    $reparse = [System.IO.FileAttributes]::ReparsePoint

    $pending = New-Object System.Collections.Generic.Stack[string]
    $pending.Push($Path)
    while ($pending.Count -gt 0) {
        $directory = New-Object System.IO.DirectoryInfo $pending.Pop()
        foreach ($entry in $directory.GetFileSystemInfos()) {
            $isLink = (($entry.Attributes -band $reparse) -eq $reparse)
            if ($entry -is [System.IO.DirectoryInfo]) {
                if ($isLink) {
                    try { $entry.Delete() } catch { $errors.Add("$($entry.FullName): $($_.Exception.Message)") }
                }
                else {
                    $pending.Push($entry.FullName)
                }
                continue
            }
            try {
                if (-not $isLink) { Invoke-ZeroFill -Path $entry.FullName }
                [System.IO.File]::Delete($entry.FullName)
            }
            catch {
                $errors.Add("$($entry.FullName): $($_.Exception.Message)")
            }
        }
    }

    try {
        Remove-Item -LiteralPath $Path -Recurse -Force
    }
    catch {
        $errors.Add("${Path}: $($_.Exception.Message)")
    }
    if ($errors.Count -gt 0) {
        throw ("Could not wipe and delete {0} item(s): {1}" -f $errors.Count, ($errors -join "; "))
    }
}

# ---------------------------------------------------------------------------
# Secret manifests
# ---------------------------------------------------------------------------

function New-SecretManifest {
    # Returns Secret YAML built client-side by kubectl (no cluster needed). Never writes it to disk.
    # $Files maps Secret key -> local file path. For kubernetes.io/tls give keys tls.crt and tls.key.
    param(
        [Parameter(Mandatory = $true)] [string]$Name,
        [Parameter(Mandatory = $true)] [string]$Namespace,
        [Parameter(Mandatory = $true)] [System.Collections.IDictionary]$Files,
        [string]$SecretType = "Opaque"
    )

    if ($SecretType -eq "kubernetes.io/tls") {
        $arguments = @(
            "create", "secret", "tls", $Name, "--namespace", $Namespace,
            "--cert=$($Files['tls.crt'])", "--key=$($Files['tls.key'])",
            "--dry-run=client", "--output=yaml"
        )
    }
    else {
        $arguments = @("create", "secret", "generic", $Name, "--namespace", $Namespace, "--dry-run=client", "--output=yaml")
        if ($SecretType -ne "Opaque") { $arguments += "--type=$SecretType" }
        foreach ($key in $Files.Keys) {
            $arguments += "--from-file=$key=$($Files[$key])"
        }
    }

    $lines = & kubectl @arguments
    if ($LASTEXITCODE -ne 0) {
        throw "kubectl could not build Secret '$Name' (exit code $LASTEXITCODE)."
    }
    return (@($lines) -join "`n")
}

function Get-SecretManifestSummary {
    # Reads only the name, type and data key names from a Secret manifest.
    param([Parameter(Mandatory = $true)] [string]$Manifest)

    $name = $null; $type = "Opaque"; $keys = @(); $section = ""
    foreach ($line in ($Manifest -split "`r?`n")) {
        if ($line -match "^(\S[^:]*):") { $section = $Matches[1] }
        if ($line -match "^type:\s*(\S+)") { $type = $Matches[1] }
        elseif ($section -eq "metadata" -and $line -match "^  name:\s*(\S+)") { $name = $Matches[1] }
        elseif ($section -eq "data" -and $line -match "^  ([^\s:]+):") { $keys += $Matches[1].Trim('"', "'") }
    }
    return [pscustomobject]@{ Name = $name; Type = $type; Keys = $keys }
}

# ---------------------------------------------------------------------------
# Main flow helpers
# ---------------------------------------------------------------------------

function Assert-LastExitCode {
    param([string]$Step)
    if ($LASTEXITCODE -ne 0) {
        throw "Step failed: $Step (exit code $LASTEXITCODE)."
    }
}

function Save-SecurePrompt {
    # Reads a hidden value, optionally validates it, and writes it to $Path (UTF-8, no BOM).
    param([string]$Prompt, [string]$Path, [scriptblock]$Validate)

    $secureValue = Read-Host -Prompt $Prompt -AsSecureString
    if ($null -eq $secureValue -or $secureValue.Length -eq 0) {
        throw "$Prompt was empty."
    }
    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureValue)
    try {
        $plainValue = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
        if ($Validate) { [void](& $Validate $plainValue) }
        [System.IO.File]::WriteAllText($Path, $plainValue, (New-Object System.Text.UTF8Encoding($false)))
    }
    finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
        $plainValue = $null
        $secureValue.Dispose()
    }
}

function New-RegistryDockerConfig {
    # Logs in with an isolated docker config (docker prompts for the password itself) and
    # returns the path of a config.json that holds the auth inline (no credential helper).
    param([string]$Directory, [string]$Server, [string]$User)

    $configDirectory = Join-Path $Directory "docker"
    [void][System.IO.Directory]::CreateDirectory($configDirectory)
    $configPath = Join-Path $configDirectory "config.json"
    # A placeholder entry stops docker from auto-selecting a credential helper (wincred, desktop),
    # so the credential lands in this file instead of the OS store.
    [System.IO.File]::WriteAllText($configPath, '{"auths":{"placeholder.invalid":{}}}', (New-Object System.Text.UTF8Encoding($false)))

    & docker --config $configDirectory login "--username=$User" $Server
    Assert-LastExitCode "docker login to the private registry"

    $config = [System.IO.File]::ReadAllText($configPath) | ConvertFrom-Json
    if ($config.credsStore -or $config.credHelpers) {
        throw "docker login stored the credential in a credential helper; cannot build traceguard-registry."
    }
    $config.auths.PSObject.Properties.Remove("placeholder.invalid")
    $entries = @($config.auths.PSObject.Properties | Where-Object { $_.Value.auth })
    if ($entries.Count -lt 1) {
        throw "docker login did not write an inline auth entry; cannot build traceguard-registry."
    }
    Invoke-ZeroFill -Path $configPath
    [System.IO.File]::WriteAllText($configPath, ($config | ConvertTo-Json -Depth 10 -Compress), (New-Object System.Text.UTF8Encoding($false)))
    $config = $null
    return $configPath
}

function Invoke-Main {
    if (-not $Context) { throw "-Context is required." }
    if (-not $ExpectedServer) {
        throw "-ExpectedServer is required: the API server URL you verified out-of-band for this context."
    }
    Assert-NamespaceName -Name $Namespace

    # 1. Refuse local targets before touching kubectl or prompting.
    $reason = Get-LocalTargetReason -ContextName $Context -Server $ExpectedServer
    if ($reason) { throw "Refusing a local/development target: $reason. Nothing was changed." }
    if (-not $ExpectedServer.StartsWith("https://")) { throw "-ExpectedServer must be an https:// URL." }

    if (-not (Get-Command kubectl -ErrorAction SilentlyContinue)) { throw "kubectl is not on PATH." }
    $kubeconfigJson = & kubectl config view -o json
    Assert-LastExitCode "read kubeconfig (kubectl config view)"
    $target = Get-ContextServer -Kubeconfig ((@($kubeconfigJson) -join "`n") | ConvertFrom-Json) -ContextName $Context
    $kubeconfigJson = $null

    $reason = Get-LocalTargetReason -ContextName $target.Context -ClusterName $target.Cluster -Server $target.Server
    if ($reason) { throw "Refusing a local/development target: $reason. Nothing was changed." }
    if ($target.Server -cne $ExpectedServer) {
        throw "Context '$Context' points to API server '$($target.Server)', which does not exactly match -ExpectedServer '$ExpectedServer'. Nothing was changed."
    }

    # 2. Prompts need a real console.
    if (-not (Test-InteractiveConsole)) {
        throw "An interactive console is required (input must not be redirected). Nothing was changed."
    }

    # 3. Non-secret choices first, so the summary can list every Secret.
    $caPath = Read-Host "Kafka CA PEM file path (blank if the brokers use a publicly trusted CA)"
    if ($caPath) { $caPath = Test-PemFile -Path $caPath -Kind Certificate -Label "Kafka CA file" }

    $certificatePath = Read-Host "TLS certificate PEM path (blank when cert-manager creates traceguard-tls)"
    $privateKeyPath = ""
    if ($certificatePath) {
        $certificatePath = Test-PemFile -Path $certificatePath -Kind Certificate -Label "TLS certificate file"
        $privateKeyPath = Test-PemFile -Path (Read-Host "TLS private key PEM path") -Kind PrivateKey -Label "TLS private key file"
    }

    $registryServer = Read-Host "Private registry server (blank if the images are publicly pullable)"
    $registryUser = ""
    if ($registryServer) {
        if ($registryServer -notmatch "^[A-Za-z0-9][A-Za-z0-9.\-:/]*$") { throw "Registry server name is not valid." }
        $registryUser = Read-Host "Registry username"
        if (-not $registryUser) { throw "Registry username was empty." }
    }

    $secretNames = @("traceguard-kafka (Opaque: username, password)", "traceguard-postgres (Opaque: url)")
    if ($caPath) { $secretNames += "traceguard-kafka-ca (Opaque: ca.crt)" }
    if ($certificatePath) { $secretNames += "traceguard-tls (kubernetes.io/tls: tls.crt, tls.key)" }
    if ($registryServer) { $secretNames += "traceguard-registry (kubernetes.io/dockerconfigjson: .dockerconfigjson)" }

    Write-Host ""
    Write-Host "Context:    $($target.Context)"
    Write-Host "Cluster:    $($target.Cluster)"
    Write-Host "API server: $($target.Server)"
    Write-Host "Namespace:  $Namespace"
    Write-Host "Secrets:"
    foreach ($secretName in $secretNames) { Write-Host "  - $secretName" }

    if ($DryRun) {
        Write-Host "DRY RUN: manifests are built client-side; nothing is applied, no namespace is created, no docker login runs."
    }
    else {
        Write-Host "Verify that this is the intended production cluster."
        if ((Read-Host "Type the exact context name to continue") -cne $Context) {
            throw "Context confirmation did not match. Nothing was changed."
        }
        if ((Read-Host "Type 'yes' to create these Secrets") -cne "yes") {
            throw "Not confirmed. Nothing was changed."
        }
    }

    # 4. Secret values live only in the restricted temp dir and are wiped in finally.
    $tempDirectory = $null
    $failure = $null
    try {
        $tempDirectory = New-RestrictedDirectory
        $usernamePath = Join-Path $tempDirectory "kafka-username"
        $passwordPath = Join-Path $tempDirectory "kafka-password"
        $databasePath = Join-Path $tempDirectory "postgres-url"
        Save-SecurePrompt -Prompt "Kafka SASL username" -Path $usernamePath
        Save-SecurePrompt -Prompt "Kafka SASL password" -Path $passwordPath
        Save-SecurePrompt -Prompt "PostgreSQL URL (postgresql://...?sslmode=verify-full)" -Path $databasePath `
            -Validate { param($value) Test-PostgresTlsUrl -Url $value }

        $manifests = New-Object System.Collections.Generic.List[string]
        $manifests.Add((New-SecretManifest -Name "traceguard-kafka" -Namespace $Namespace `
                    -Files ([ordered]@{ username = $usernamePath; password = $passwordPath })))
        $manifests.Add((New-SecretManifest -Name "traceguard-postgres" -Namespace $Namespace -Files ([ordered]@{ url = $databasePath })))
        if ($caPath) {
            $manifests.Add((New-SecretManifest -Name "traceguard-kafka-ca" -Namespace $Namespace -Files ([ordered]@{ "ca.crt" = $caPath })))
        }
        if ($certificatePath) {
            $manifests.Add((New-SecretManifest -Name "traceguard-tls" -Namespace $Namespace -SecretType "kubernetes.io/tls" `
                        -Files ([ordered]@{ "tls.crt" = $certificatePath; "tls.key" = $privateKeyPath })))
        }
        if ($registryServer) {
            if ($DryRun) {
                # No docker login in a dry run: the registry password never leaves this machine.
                $dockerConfigPath = Join-Path $tempDirectory "dryrun-dockerconfig.json"
                [System.IO.File]::WriteAllText($dockerConfigPath, '{"auths":{"dry-run.invalid":{"auth":"ZHJ5LXJ1bjpkcnktcnVu"}}}',
                    (New-Object System.Text.UTF8Encoding($false)))
            }
            else {
                $dockerConfigPath = New-RegistryDockerConfig -Directory $tempDirectory -Server $registryServer -User $registryUser
            }
            $manifests.Add((New-SecretManifest -Name "traceguard-registry" -Namespace $Namespace `
                        -SecretType "kubernetes.io/dockerconfigjson" -Files ([ordered]@{ ".dockerconfigjson" = $dockerConfigPath })))
        }

        if ($DryRun) {
            foreach ($manifest in $manifests) {
                $summary = Get-SecretManifestSummary -Manifest $manifest
                Write-Host ("DRY RUN Secret {0}  type={1}  keys={2}" -f $summary.Name, $summary.Type, ($summary.Keys -join ","))
            }
            Write-Host "DRY RUN complete: nothing was applied."
            return
        }

        $existing = & kubectl --context $Context get namespace $Namespace --ignore-not-found -o name
        Assert-LastExitCode "check namespace '$Namespace'"
        if (-not $existing) {
            & kubectl --context $Context create namespace $Namespace
            Assert-LastExitCode "create namespace '$Namespace'"
        }

        # The manifests are ASCII only (base64 data, DNS-style names), so the native pipe's
        # encoding does not matter. Server-side apply does not copy the data into the
        # kubectl.kubernetes.io/last-applied-configuration annotation like client-side apply does.
        foreach ($manifest in $manifests) {
            $summary = Get-SecretManifestSummary -Manifest $manifest
            $manifest | & kubectl --context $Context --namespace $Namespace apply --server-side `
                --field-manager=traceguard-provision -f -
            Assert-LastExitCode "apply Secret '$($summary.Name)'"
        }
        $manifests = $null
        if ($registryServer) {
            Write-Host "Add imagePullSecrets: [{ name: traceguard-registry }] to values-prod.yaml if the images are private."
        }
        Write-Host "Production Secrets are provisioned. Review values-prod.yaml and the deployment runbook before installing."
    }
    catch {
        $failure = $_
        throw
    }
    finally {
        if ($tempDirectory) {
            try {
                Remove-SensitiveDirectory -Path $tempDirectory
            }
            catch {
                Write-Warning ("Cleanup failed; remove '{0}' by hand. {1}" -f $tempDirectory, $_.Exception.Message)
                if (-not $failure) { throw }
            }
        }
    }
}

if ($MyInvocation.InvocationName -ne ".") {
    try {
        Invoke-Main
    }
    catch {
        Write-Host ("ERROR: " + $_.Exception.Message) -ForegroundColor Red
        exit 1
    }
}
