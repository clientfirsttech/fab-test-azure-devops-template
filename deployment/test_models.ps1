<#
.SYNOPSIS
  Runs the DAX tests of every semantic model under sample/ against its published copy.
.DESCRIPTION
  Reads FABRIC_WORKSPACE_ID and TEST_ENVIRONMENT, which azure-pipelines.yml sets by branch.
  Runs <name>.<TEST_ENVIRONMENT>.Tests functions, then <name>.ANY.Tests functions.
  Exits 1 if any model's tests fail or cannot run. Warns about a model that has no tests.
#>
$ErrorActionPreference = 'Stop'
$results = 'fab-test-results'

$environment = $env:TEST_ENVIRONMENT
foreach ($variable in 'FABRIC_WORKSPACE_ID', 'TEST_ENVIRONMENT') {
    if ([string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($variable))) { throw "$variable is not set." }
}

function Write-Issue([string]$Type, [string]$Message) {
    Write-Host "##vso[task.logissue type=$Type]$Message"
}

# pql-test matches the environment name exactly, so ANY needs its own run.
$models = @(Get-ChildItem sample -Recurse -Directory -Filter *.SemanticModel)
$tested = @()
$failed = $false
$untested = $false

foreach ($suite in $environment, 'ANY') {
    # Tests run from functions saved in the model; a .dax file alone does not run.
    $toTest = @()
    foreach ($model in $models) {
        $name = $model.Name -replace '\.SemanticModel$'
        $functions = @(Get-ChildItem -LiteralPath "$($model.FullName)/definition" -Recurse -File -Filter *.tmdl |
            Select-String -Pattern "^function '?([^'=]+\.$suite\.Tests?)'?\s*=" |
            ForEach-Object { $_.Matches[0].Groups[1].Value })
        $files = @(Get-ChildItem -LiteralPath $model.FullName -Recurse -File -Filter "*.$suite.Tests.dax" |
            ForEach-Object { $_.BaseName })
        foreach ($file in $files | Where-Object { $_ -notin $functions }) {
            Write-Issue error "$name has $file.dax, but the model has no $file function, so it did not run."
            $failed = $true
        }
        if ($functions) { $toTest += $name }
    }
    if (-not $toTest) { continue }

    # Each run gets its own folder so the second does not overwrite the first.
    $output = "$results/dax-$suite"
    Remove-Item $output -Recurse -Force -ErrorAction SilentlyContinue
    # fab-test reads the workspace from FABRIC_WORKSPACE_ID.
    fab-test pql-test --env $suite --artifact-dir sample --output-dir $output -q
    if ($LASTEXITCODE -ne 0) { $failed = $true }

    # fab-test exits 0 when it could not run any test, so check each model's result.
    foreach ($name in $toTest) {
        $tested += $name
        $envelope = "$output/pql_test/$name/envelope.json"
        $result = $null
        if (Test-Path -LiteralPath $envelope) {
            $result = Get-Content -LiteralPath $envelope -Raw -Encoding UTF8 | ConvertFrom-Json
        }
        if ($result.status -eq 'passed') {
            Write-Host "$name $suite $($result.message)"
        } else {
            $reason = if ($result) { $result.message } else { 'no result was written' }
            Write-Issue error "$name $suite DAX tests did not pass: $reason"
            $failed = $true
        }
    }
}

foreach ($model in $models) {
    $name = $model.Name -replace '\.SemanticModel$'
    if ($name -notin $tested) {
        Write-Issue warning "$name has no $environment or ANY test functions, so it was not tested."
        $untested = $true
    }
}
if (-not $tested -and -not $failed) {
    Write-Issue error "No model under sample/ has $environment or ANY tests."
    $failed = $true
}
if ($failed) { exit 1 }
if ($untested) { Write-Host '##vso[task.complete result=SucceededWithIssues]' }
exit 0
