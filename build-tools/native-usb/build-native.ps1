[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$SourceDirectory,
    [Parameter(Mandatory=$true)][string]$BuildDirectory,
    [Parameter(Mandatory=$true)][ValidateSet('Release','Debug')][string]$Configuration
)

$ErrorActionPreference = 'Stop'
$toolRoot = [IO.Path]::GetFullPath($PSScriptRoot)
$source = [IO.Path]::GetFullPath($SourceDirectory)
$build = [IO.Path]::GetFullPath($BuildDirectory)
$toolchain = Join-Path $toolRoot 'toolchain'
$cmake = Join-Path $toolRoot 'cmake\cmake-4.4.5-windows-x86_64\bin\cmake.exe'
$ctest = Join-Path $toolRoot 'cmake\cmake-4.4.5-windows-x86_64\bin\ctest.exe'
$ninja = Join-Path $toolRoot 'ninja\ninja.exe'

if (-not (Test-Path -LiteralPath (Join-Path $source 'CMakeLists.txt'))) { throw "CMakeLists.txt not found under source: $source" }
foreach ($required in @($cmake,$ctest,$ninja)) { if (-not (Test-Path -LiteralPath $required)) { throw "Portable build tool missing: $required" } }

$vcRoot = Join-Path $toolchain 'VC\Tools\MSVC'
$vcVersion = Get-ChildItem -LiteralPath $vcRoot -Directory | Sort-Object Name -Descending | Select-Object -First 1
if (-not $vcVersion) { throw "Portable MSVC toolset missing under $vcRoot" }
$vc = $vcVersion.FullName
$vcBin = Join-Path $vc 'bin\Hostx64\x64'
$sdkRoot = Join-Path $toolchain 'Windows Kits\10'
$sdkIncludeRoot = Join-Path $sdkRoot 'Include'
$sdkLibRoot = Join-Path $sdkRoot 'Lib'
$sdkVersion = Get-ChildItem -LiteralPath $sdkIncludeRoot -Directory -ErrorAction SilentlyContinue | Where-Object { Test-Path (Join-Path $_.FullName 'um\Windows.h') } | Sort-Object Name -Descending | Select-Object -First 1
if (-not $sdkVersion) { throw "Windows SDK headers are not extracted under $sdkIncludeRoot" }
$sdk = $sdkVersion.Name
$sdkInclude = Join-Path $sdkIncludeRoot $sdk
$sdkLib = Join-Path $sdkLibRoot $sdk
$sdkBin = Join-Path $sdkRoot 'bin\10.0.26100.0\x64'

$includeDirs = @((Join-Path $vc 'include'),(Join-Path $sdkInclude 'ucrt'),(Join-Path $sdkInclude 'shared'),(Join-Path $sdkInclude 'um'),(Join-Path $sdkInclude 'winrt'),(Join-Path $sdkInclude 'cppwinrt'))
$libDirs = @((Join-Path $vc 'lib\x64'),(Join-Path $sdkLib 'ucrt\x64'),(Join-Path $sdkLib 'um\x64'))
foreach ($path in @($vcBin)+$includeDirs+$libDirs) { if (-not (Test-Path -LiteralPath $path)) { throw "Required MSVC/SDK path missing: $path" } }
foreach ($library in @((Join-Path $libDirs[0] 'libcmt.lib'),(Join-Path $libDirs[1] 'ucrt.lib'),(Join-Path $libDirs[2] 'kernel32.lib'))) { if (-not (Test-Path -LiteralPath $library)) { throw "Required linker library missing: $library" } }

# Save and restore every environment variable this script owns. Children inherit these local values only.
$envNames = @('PATH','INCLUDE','LIB','VCINSTALLDIR','VSINSTALLDIR','VCToolsInstallDir','VCToolsVersion','WindowsSdkDir','WindowsSdkVersion','WindowsSDKVersion','WindowsSdkBinPath','UniversalCRTSdkDir','UCRTVersion','VSCMD_ARG_HOST_ARCH','VSCMD_ARG_TGT_ARCH')
$old = @{}
foreach ($name in $envNames) { $old[$name] = [Environment]::GetEnvironmentVariable($name,'Process') }
try {
    $env:VCINSTALLDIR = Join-Path $toolchain 'VC\'
    $env:VSINSTALLDIR = $toolchain.TrimEnd('\') + '\'
    $env:VCToolsInstallDir = $vc.TrimEnd('\') + '\'
    $env:VCToolsVersion = $vcVersion.Name
    $env:WindowsSdkDir = $sdkRoot.TrimEnd('\') + '\'
    $env:WindowsSdkVersion = $sdk + '\'
    $env:WindowsSDKVersion = $sdk + '\'
    $env:WindowsSdkBinPath = (Join-Path $sdkRoot 'bin') + '\'
    $env:UniversalCRTSdkDir = $env:WindowsSdkDir
    $env:UCRTVersion = $sdk
    $env:VSCMD_ARG_HOST_ARCH = 'x64'
    $env:VSCMD_ARG_TGT_ARCH = 'x64'
    $env:INCLUDE = $includeDirs -join ';'
    $env:LIB = $libDirs -join ';'
    $env:PATH = (@($vcBin,$sdkBin,(Split-Path -Parent $ninja),(Split-Path -Parent $cmake)) + ($old.PATH -split ';' | Where-Object { $_ })) -join ';'

    New-Item -ItemType Directory -Force -Path $build | Out-Null
    $configureArgs = @('-S', $source, '-B', $build, '-G', 'Ninja',
        "-DCMAKE_MAKE_PROGRAM=$ninja", "-DCMAKE_BUILD_TYPE=$Configuration",
        '-DCMAKE_C_COMPILER=cl.exe', '-DCMAKE_CXX_COMPILER=cl.exe', "-DCMAKE_SYSTEM_VERSION=$sdk")
    & $cmake @configureArgs
    if ($LASTEXITCODE -ne 0) { throw "CMake configure failed ($LASTEXITCODE)" }

    & $cmake --build $build --config $Configuration --target iPhoneMirror.Core
    if ($LASTEXITCODE -ne 0) { throw "Building iPhoneMirror.Core failed ($LASTEXITCODE)" }
    # Build the default target as well so CTest's offline native test executables exist.
    & $cmake --build $build --config $Configuration
    if ($LASTEXITCODE -ne 0) { throw "Building native test targets failed ($LASTEXITCODE)" }

    $testList = & $ctest --test-dir $build -C $Configuration --show-only=json-v1
    if ($LASTEXITCODE -ne 0) { throw "CTest discovery failed ($LASTEXITCODE)" }
    $testJson = ($testList -join "`n") | ConvertFrom-Json
    if (@($testJson.tests).Count -eq 0) { throw 'CMake registered no CTest tests; refusing to report a native test pass.' }
    & $ctest --test-dir $build -C $Configuration --output-on-failure
    if ($LASTEXITCODE -ne 0) { throw "Native CTest suite failed ($LASTEXITCODE)" }

    $dll = Join-Path $build 'src\Core\ControllerMapping.Native.dll'
    if (-not (Test-Path -LiteralPath $dll)) { throw "Expected native DLL was not produced: $dll" }
    Write-Output $dll
} finally {
    foreach ($name in $envNames) { [Environment]::SetEnvironmentVariable($name,$old[$name],'Process') }
}
