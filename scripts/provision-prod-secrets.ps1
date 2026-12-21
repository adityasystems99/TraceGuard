[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Context,

    [string]$Namespace = "traceguard-prod"
)

$ErrorActionPreference = "Stop"

$availableContexts = & kubectl config get-contexts -o name
if ($LASTEXITCODE -ne 0) {
    throw "Unable to read kubectl contexts."
}
if ($availableContexts -notcontains $Context) {
    throw "Context '$Context' is not present in the local kubeconfig."
}

$server = & kubectl config view --minify --context $Context -o "jsonpath={.clusters[0].cluster.server}"
if ($LASTEXITCODE -ne 0) {
    throw "Unable to inspect the API server for context '$Context'."
}
Write-Host "Target context: $Context"
Write-Host "API server: $server"
Write-Host "Namespace: $Namespace"
Write-Host "Verify that this is the intended production cluster."
if ((Read-Host "Type the exact context name to continue") -cne $Context) {
    throw "Context confirmation did not match; no secrets were written."
}

$tempDirectory = Join-Path $env:TEMP ("traceguard-prod-" + [Guid]::NewGuid().ToString("N"))
try {
    [void][System.IO.Directory]::CreateDirectory($tempDirectory)
    $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
    $directoryAcl = New-Object System.Security.AccessControl.DirectorySecurity
    $directoryAcl.SetAccessRuleProtection($true, $false)
    $inheritance = [Enum]::ToObject(
        [System.Security.AccessControl.InheritanceFlags],
        ([int][System.Security.AccessControl.InheritanceFlags]::ContainerInherit -bor
            [int][System.Security.AccessControl.InheritanceFlags]::ObjectInherit)
    )
    $directoryRule = [System.Security.AccessControl.FileSystemAccessRule]::new(
        $identity,
        [System.Security.AccessControl.FileSystemRights]::FullControl,
        $inheritance,
        [System.Security.AccessControl.PropagationFlags]::None,
        [System.Security.AccessControl.AccessControlType]::Allow
    )
    $directoryAcl.AddAccessRule($directoryRule)
    Set-Acl -LiteralPath $tempDirectory -AclObject $directoryAcl

    function Save-SecurePrompt {
        param([string]$Prompt, [string]$Path)

        $secureValue = Read-Host $Prompt -AsSecureString
        if ($secureValue.Length -eq 0) {
            throw "A required secret value was empty."
        }
        $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureValue)
        try {
            $plainValue = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
            [System.IO.File]::WriteAllText($Path, $plainValue, [System.Text.UTF8Encoding]::new($false))
        }
        finally {
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
        }
    }

    function Invoke-SecretApply {
        param(
            [string]$Name,
            [hashtable]$Files,
            [string]$Type = ""
        )

        $createArgs = @(
            "--context", $Context, "create", "secret", "generic", $Name,
            "--namespace", $Namespace, "--dry-run=client", "--output=yaml"
        )
        if ($Type) {
            $createArgs += @("--type", $Type)
        }
        foreach ($key in $Files.Keys) {
            $createArgs += "--from-file=$key=$($Files[$key])"
        }
        $manifestLines = & kubectl @createArgs
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to prepare Secret '$Name'."
        }
        $manifestPath = Join-Path $tempDirectory ($Name + ".yaml")
        [System.IO.File]::WriteAllText(
            $manifestPath,
            ($manifestLines -join [Environment]::NewLine),
            [System.Text.UTF8Encoding]::new($false)
        )
        & kubectl --context $Context apply -f $manifestPath
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to apply Secret '$Name'."
        }
        Write-Host "Applied Secret '$Name' in namespace '$Namespace'."
    }

    $namespaceResource = & kubectl --context $Context get namespace $Namespace --ignore-not-found -o name
    if ($LASTEXITCODE -ne 0) {
        throw "Unable to check namespace '$Namespace'."
    }
    if (-not $namespaceResource) {
        & kubectl --context $Context create namespace $Namespace
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to create namespace '$Namespace'."
        }
    }

    $usernamePath = Join-Path $tempDirectory "kafka-username"
    $passwordPath = Join-Path $tempDirectory "kafka-password"
    $databasePath = Join-Path $tempDirectory "postgres-url"
    Save-SecurePrompt "Kafka SASL username" $usernamePath
    Save-SecurePrompt "Kafka SASL password" $passwordPath
    Save-SecurePrompt "PostgreSQL TLS URL (postgresql://...)" $databasePath
    Invoke-SecretApply "traceguard-kafka" @{
        username = $usernamePath
        password = $passwordPath
    }
    Invoke-SecretApply "traceguard-postgres" @{ url = $databasePath }

    $caPath = Read-Host "Kafka CA PEM file path (blank if public/system CA trust is sufficient)"
    if ($caPath) {
        if (-not (Test-Path -LiteralPath $caPath -PathType Leaf)) {
            throw "Kafka CA file not found."
        }
        Invoke-SecretApply "traceguard-kafka-ca" @{ "ca.crt" = (Resolve-Path -LiteralPath $caPath).Path }
    }

    $registryServer = Read-Host "Private registry server (blank if the images are publicly pullable)"
    if ($registryServer) {
        $registryUser = Read-Host "Registry username"
        $dockerConfigDirectory = Join-Path $tempDirectory "docker"
        [void][System.IO.Directory]::CreateDirectory($dockerConfigDirectory)
        $dockerArgs = @("--config", $dockerConfigDirectory, "login", "--username", $registryUser, $registryServer)
        & docker @dockerArgs
        if ($LASTEXITCODE -ne 0) {
            throw "Registry login failed."
        }
        $dockerConfigPath = Join-Path $dockerConfigDirectory "config.json"
        if (-not (Test-Path -LiteralPath $dockerConfigPath -PathType Leaf)) {
            throw "Docker login did not create its isolated config file."
        }
        Invoke-SecretApply "traceguard-registry" @{
            ".dockerconfigjson" = $dockerConfigPath
        } "kubernetes.io/dockerconfigjson"
        Write-Host "If this Secret is needed, add imagePullSecrets: [{ name: traceguard-registry }] to values-prod.yaml."
    }

    $certificatePath = Read-Host "TLS certificate PEM path (blank when cert-manager creates traceguard-tls)"
    if ($certificatePath) {
        $privateKeyPath = Read-Host "TLS private key PEM path"
        if (-not (Test-Path -LiteralPath $certificatePath -PathType Leaf) -or
            -not (Test-Path -LiteralPath $privateKeyPath -PathType Leaf)) {
            throw "TLS certificate or private key file not found."
        }
        Invoke-SecretApply "traceguard-tls" @{
            "tls.crt" = (Resolve-Path -LiteralPath $certificatePath).Path
            "tls.key" = (Resolve-Path -LiteralPath $privateKeyPath).Path
        } "kubernetes.io/tls"
    }

    Write-Host "Core production Secrets are provisioned. Review values-prod.yaml and the deployment runbook before installing."
}
finally {
    if (Test-Path -LiteralPath $tempDirectory) {
        Remove-Item -LiteralPath $tempDirectory -Recurse -Force -ErrorAction Stop
    }
}
