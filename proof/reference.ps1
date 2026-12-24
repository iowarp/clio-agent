$ErrorActionPreference='Stop'
uv lock --check --python 3.14
if ($LASTEXITCODE){throw 'lock drift'}
$constraints="$env:RUNNER_TEMP\desktop-constraints.txt"
uv export --project . --frozen --no-hashes --no-emit-project --extra argonne --extra copilot --extra desktop --extra flowcept -o $constraints | Out-Null
if ($LASTEXITCODE){throw 'export failed'}
Select-String -Path $constraints -Pattern '^clio-(kit|schemas) '
$envdir="$env:RUNNER_TEMP\kit-ref"
uv venv --python 3.14 $envdir
if ($LASTEXITCODE){throw 'venv failed'}
$py="$envdir\Scripts\python.exe"
uv pip install --python $py --constraint $constraints clio-kit==2.15.0 clio-schemas==0.9.15
if ($LASTEXITCODE){throw 'constraint install failed'}
& $py -I -B proof\audit.py reference
if ($LASTEXITCODE){throw 'reference acquisition failed'}
git diff --exit-code -- pyproject.toml uv.lock
if ($LASTEXITCODE){throw 'lock drift'}
