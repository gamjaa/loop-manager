[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [string]$TargetPath
)

$ErrorActionPreference = 'Stop'
$sourceRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path

if (-not (Test-Path -LiteralPath $TargetPath -PathType Container)) {
    throw "대상 디렉터리가 존재하지 않습니다: $TargetPath"
}

$target = (Resolve-Path -LiteralPath $TargetPath).Path
if ($target -eq $sourceRoot) {
    throw '복사 원본과 같은 디렉터리는 지정할 수 없습니다.'
}
$directories = @(
    (Join-Path $target 'docs')
    (Join-Path $target 'docs/design')
    (Join-Path $target 'docs/plans')
    (Join-Path $target 'docs/plans/archive')
    (Join-Path $target 'docs/requirements')
    (Join-Path $target 'docs/requirements/archive')
)
New-Item -ItemType Directory -Path $directories -Force | Out-Null

Copy-Item -LiteralPath (Join-Path $sourceRoot 'docs/PLANS.md') -Destination (Join-Path $target 'docs/PLANS.md') -Force
Set-Content -LiteralPath (Join-Path $target 'docs/FUTURE_IDEAS.md') -Value '# 후속 아이디어' -Encoding utf8
$templates = Join-Path $sourceRoot '.agents/skills/product-design/templates'
foreach ($name in 'PRODUCT', 'ARCHITECTURE') {
    $template = Join-Path $target "docs/$name.template.md"
    if (-not (Test-Path -LiteralPath $template -PathType Leaf)) {
        $template = Join-Path $templates "$name.template.md"
    }
    Copy-Item -LiteralPath $template -Destination (Join-Path $target "docs/$name.md") -Force
}

Write-Output "Loop Manager 프로젝트 파일을 복사했습니다: $target"
