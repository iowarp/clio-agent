$ErrorActionPreference = 'Stop'
$raw = [Console]::In.ReadToEnd()
$payload = $raw | ConvertFrom-Json
$code = [string]$payload.command
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseInput($code, [ref]$tokens, [ref]$errors)
if ($null -eq $ast -or ($null -ne $errors -and $errors.Count -gt 0)) {
    [Console]::Out.Write('DENY')
    exit 0
}

$reads = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
foreach ($r in $payload.reads) { [void]$reads.Add([string]$r) }

$scriptBlockCmds = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
foreach ($c in @('where-object','where','?','foreach-object','foreach','%','select-object','select','sort-object','sort','group-object','group','format-table','ft','format-list','fl','format-wide','fw','format-custom','fc')) {
    [void]$scriptBlockCmds.Add($c)
}

$safeTypes = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
foreach ($t in @('pscustomobject','ordered','int','int32','int64','long','double','decimal','float','single','string','bool','boolean','datetime','timespan','array','hashtable','object','object[]','string[]','int[]','double[]')) {
    [void]$safeTypes.Add($t)
}

$blockedAssignVars = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
foreach ($v in @('psdefaultparametervalues','executioncontext','profile','home','pwd','pid','pshome','ofs','input','args','myinvocation','pscmdlet')) {
    [void]$blockedAssignVars.Add($v)
}

$blockedReadVars = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
foreach ($v in @('executioncontext','myinvocation','pscmdlet','psdefaultparametervalues')) {
    [void]$blockedReadVars.Add($v)
}

$regReads = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
[void]$regReads.Add('query')

$scReads = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
foreach ($s in @('query','queryex','qc','qdescription','qfailure','enumdepend','getdisplayname','getkeyname')) {
    [void]$scReads.Add($s)
}

$gitReads = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
foreach ($g in @('status','log','diff','show','rev-parse','ls-files','ls-tree','cat-file','describe','shortlog','blame','annotate','grep','ls-remote','merge-base','rev-list','for-each-ref','show-ref','name-rev','check-ignore')) {
    [void]$gitReads.Add($g)
}

$gitValueFlags = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::Ordinal)
foreach ($f in @('-C','--git-dir','--work-tree','-c')) { [void]$gitValueFlags.Add($f) }

$safeStaticMemberTypes = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
foreach ($t in @(
    'math','system.math',
    'io.fileattributes','system.io.fileattributes',
    'io.searchoption','system.io.searchoption',
    'stringcomparison','system.stringcomparison',
    'datetime','system.datetime',
    'timespan','system.timespan',
    'io.path','system.io.path',
    'text.regularexpressions.regexoptions','system.text.regularexpressions.regexoptions'
)) { [void]$safeStaticMemberTypes.Add($t) }

$safePureInstanceMethods = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
foreach ($m in @(
    'tostring','substring','trim','trimstart','trimend',
    'tolower','tolowerinvariant','toupper','toupperinvariant',
    'replace','split','startswith','endswith','contains',
    'indexof','lastindexof','padleft','padright','normalize'
)) { [void]$safePureInstanceMethods.Add($m) }

$safeStaticPathMethods = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
foreach ($m in @(
    'getfilename','getfilenamewithoutextension','getextension',
    'getdirectoryname','getfullpath','getrelativepath','combine','join'
)) { [void]$safeStaticPathMethods.Add($m) }

$secretDriveRx = [regex]::new('(?i)(?:^|[\s"''\\/])(?:env|variable|cert):')

function Test-RedirectionSafe($redirs) {
    if ($null -eq $redirs) { return $true }
    foreach ($r in $redirs) {
        $t = $r.GetType().Name
        if ($t -eq 'MergingRedirectionAst') {
            if ($r.FromStream.ToString() -ne 'Error' -or $r.ToStream.ToString() -ne 'Output') {
                return $false
            }
        } elseif ($t -eq 'FileRedirectionAst') {
            $fs = $r.FromStream.ToString()
            if (($fs -ne 'Error' -and $fs -ne 'All') -or $r.Append) {
                return $false
            }
            $loc = $r.Location
            if ($loc.GetType().Name -ne 'VariableExpressionAst' -or -not $loc.VariablePath.IsUnscopedVariable -or $loc.VariablePath.UserPath -ne 'null') {
                return $false
            }
        } else {
            return $false
        }
    }
    return $true
}

function Test-SubcommandRead($name, $elements) {
    $lower = $name.ToLowerInvariant()
    $argsList = @()
    for ($i = 1; $i -lt $elements.Count; $i++) {
        $el = $elements[$i]
        $et = $el.GetType().Name
        if ($et -eq 'StringConstantExpressionAst') {
            $argsList += $el.Value
        } elseif ($et -eq 'CommandParameterAst') {
            $argsList += ('-' + $el.ParameterName)
            if ($null -ne $el.Argument -and $el.Argument.GetType().Name -eq 'StringConstantExpressionAst') {
                $argsList += $el.Argument.Value
            }
        } else {
            $argsList += ''
        }
    }
    if ($argsList.Count -eq 0) { return $false }
    if ($lower -eq 'reg' -or $lower -eq 'reg.exe') {
        return $regReads.Contains($argsList[0])
    }
    if ($lower -eq 'sc.exe') {
        return $scReads.Contains($argsList[0])
    }
    if ($lower -eq 'git' -or $lower -eq 'git.exe') {
        $idx = 0
        while ($idx -lt $argsList.Count) {
            $tok = $argsList[$idx]
            if ($gitValueFlags.Contains($tok)) {
                $idx += 2
                continue
            }
            if ($tok.StartsWith('--git-dir=') -or $tok.StartsWith('--work-tree=') -or $tok -eq '--no-pager' -or $tok -eq '-p' -or $tok -eq '--paginate') {
                $idx += 1
                continue
            }
            return $gitReads.Contains($tok)
        }
    }
    return $false
}

function Test-NodeSafe($node, [int]$depth, [bool]$allowScriptBlock) {
    if ($null -eq $node) { return $true }
    if ($depth -gt 24) { return $false }
    $t = $node.GetType().Name
    switch ($t) {
        'ScriptBlockAst' {
            if ($null -ne $node.ParamBlock -or $null -ne $node.DynamicParamBlock) { return $false }
            if ($null -ne $node.UsingStatements -and $node.UsingStatements.Count -gt 0) { return $false }
            foreach ($blk in @($node.BeginBlock, $node.ProcessBlock, $node.EndBlock)) {
                if ($null -ne $blk -and -not (Test-NodeSafe $blk ($depth + 1) $false)) { return $false }
            }
            return $true
        }
        'NamedBlockAst' {
            if ($null -ne $node.Traps -and $node.Traps.Count -gt 0) { return $false }
            foreach ($st in $node.Statements) {
                if (-not (Test-NodeSafe $st ($depth + 1) $false)) { return $false }
            }
            return $true
        }
        'StatementBlockAst' {
            if ($null -ne $node.Traps -and $node.Traps.Count -gt 0) { return $false }
            foreach ($st in $node.Statements) {
                if (-not (Test-NodeSafe $st ($depth + 1) $false)) { return $false }
            }
            return $true
        }
        'PipelineAst' {
            if ($node.PSObject.Properties['Background'] -and $node.Background) { return $false }
            $singleSB = $allowScriptBlock -and ($node.PipelineElements.Count -eq 1)
            foreach ($el in $node.PipelineElements) {
                if (-not (Test-NodeSafe $el ($depth + 1) $singleSB)) { return $false }
            }
            return $true
        }
        'PipelineChainAst' {
            if ($node.PSObject.Properties['Background'] -and $node.Background) { return $false }
            return (Test-NodeSafe $node.LhsPipelineChain ($depth + 1) $false) -and (Test-NodeSafe $node.RhsPipeline ($depth + 1) $false)
        }
        'CommandAst' {
            if ($node.InvocationOperator.ToString() -ne 'Unknown') { return $false }
            if (-not (Test-RedirectionSafe $node.Redirections)) { return $false }
            if ($node.CommandElements.Count -eq 0) { return $false }
            $head = $node.CommandElements[0]
            if ($head.GetType().Name -ne 'StringConstantExpressionAst') { return $false }
            if ($head.StringConstantType.ToString() -ne 'BareWord') { return $false }
            $name = $head.Value
            if ([string]::IsNullOrWhiteSpace($name) -or $name.Contains('\') -or $name.Contains('/')) { return $false }
            if (-not ($reads.Contains($name) -or (Test-SubcommandRead $name $node.CommandElements))) { return $false }
            $allowSB = $scriptBlockCmds.Contains($name)
            for ($i = 1; $i -lt $node.CommandElements.Count; $i++) {
                if (-not (Test-NodeSafe $node.CommandElements[$i] ($depth + 1) $allowSB)) { return $false }
            }
            return $true
        }
        'CommandParameterAst' {
            if ($null -ne $node.Argument) {
                return (Test-NodeSafe $node.Argument ($depth + 1) $allowScriptBlock)
            }
            return $true
        }
        'CommandExpressionAst' {
            if (-not (Test-RedirectionSafe $node.Redirections)) { return $false }
            return (Test-NodeSafe $node.Expression ($depth + 1) $allowScriptBlock)
        }
        'AssignmentStatementAst' {
            $op = $node.Operator.ToString()
            if ($op -ne 'Equals' -and $op -ne 'PlusEquals') { return $false }
            if ($node.Left.GetType().Name -ne 'VariableExpressionAst') { return $false }
            $vp = $node.Left.VariablePath
            if ($vp.IsDriveQualified -or -not $vp.IsUnscopedVariable) { return $false }
            if ($blockedAssignVars.Contains($vp.UserPath)) { return $false }
            return (Test-NodeSafe $node.Right ($depth + 1) $false)
        }
        'IfStatementAst' {
            foreach ($clause in $node.Clauses) {
                if (-not (Test-NodeSafe $clause.Item1 ($depth + 1) $false)) { return $false }
                if (-not (Test-NodeSafe $clause.Item2 ($depth + 1) $false)) { return $false }
            }
            if ($null -ne $node.ElseClause) {
                if (-not (Test-NodeSafe $node.ElseClause ($depth + 1) $false)) { return $false }
            }
            return $true
        }
        'ForEachStatementAst' {
            if ($node.Flags.ToString() -ne 'None') { return $false }
            $vp = $node.Variable.VariablePath
            if ($vp.IsDriveQualified -or -not $vp.IsUnscopedVariable) { return $false }
            if ($blockedAssignVars.Contains($vp.UserPath)) { return $false }
            if (-not (Test-NodeSafe $node.Condition ($depth + 1) $false)) { return $false }
            return (Test-NodeSafe $node.Body ($depth + 1) $false)
        }
        'TryStatementAst' {
            if (-not (Test-NodeSafe $node.Body ($depth + 1) $false)) { return $false }
            foreach ($c in $node.CatchClauses) {
                if (-not (Test-NodeSafe $c.Body ($depth + 1) $false)) { return $false }
            }
            if ($null -ne $node.Finally) {
                if (-not (Test-NodeSafe $node.Finally ($depth + 1) $false)) { return $false }
            }
            return $true
        }
        'ConstantExpressionAst' { return $true }
        'StringConstantExpressionAst' {
            if ($secretDriveRx.IsMatch($node.Value)) { return $false }
            return $true
        }
        'ExpandableStringExpressionAst' {
            if ($secretDriveRx.IsMatch($node.Value)) { return $false }
            foreach ($ne in $node.NestedExpressions) {
                if (-not (Test-NodeSafe $ne ($depth + 1) $false)) { return $false }
            }
            return $true
        }
        'VariableExpressionAst' {
            $vp = $node.VariablePath
            if ($vp.IsDriveQualified) { return $false }
            if ($blockedReadVars.Contains($vp.UserPath)) { return $false }
            return $true
        }
        'MemberExpressionAst' {
            if ($node.Static) {
                if ($node.Expression.GetType().Name -ne 'TypeExpressionAst') { return $false }
                $tn = $node.Expression.TypeName.FullName
                if (-not $safeStaticMemberTypes.Contains($tn)) { return $false }
                return (Test-NodeSafe $node.Member ($depth + 1) $false)
            }
            if (-not (Test-NodeSafe $node.Expression ($depth + 1) $false)) { return $false }
            return (Test-NodeSafe $node.Member ($depth + 1) $false)
        }
        'InvokeMemberExpressionAst' {
            if ($node.Static) {
                if ($node.Expression.GetType().Name -ne 'TypeExpressionAst') { return $false }
                $tn = $node.Expression.TypeName.FullName.ToLowerInvariant()
                $mname = if ($node.Member.GetType().Name -eq 'StringConstantExpressionAst') { $node.Member.Value } else { '' }
                $okStatic = ($tn -eq 'math' -or $tn -eq 'system.math') -or (
                    ($tn -eq 'io.path' -or $tn -eq 'system.io.path') -and $safeStaticPathMethods.Contains($mname)
                )
                if (-not $okStatic) { return $false }
                foreach ($a in $node.Arguments) {
                    if (-not (Test-NodeSafe $a ($depth + 1) $false)) { return $false }
                }
                return $true
            }
            if ($node.Member.GetType().Name -ne 'StringConstantExpressionAst') { return $false }
            if (-not $safePureInstanceMethods.Contains($node.Member.Value)) { return $false }
            if (-not (Test-NodeSafe $node.Expression ($depth + 1) $false)) { return $false }
            foreach ($a in $node.Arguments) {
                if (-not (Test-NodeSafe $a ($depth + 1) $false)) { return $false }
            }
            return $true
        }
        'IndexExpressionAst' {
            return (Test-NodeSafe $node.Target ($depth + 1) $false) -and (Test-NodeSafe $node.Index ($depth + 1) $false)
        }
        'ParenExpressionAst' {
            return (Test-NodeSafe $node.Pipeline ($depth + 1) $false)
        }
        'SubExpressionAst' {
            return (Test-NodeSafe $node.SubExpression ($depth + 1) $false)
        }
        'ArrayExpressionAst' {
            return (Test-NodeSafe $node.SubExpression ($depth + 1) $false)
        }
        'ArrayLiteralAst' {
            foreach ($el in $node.Elements) {
                if (-not (Test-NodeSafe $el ($depth + 1) $allowScriptBlock)) { return $false }
            }
            return $true
        }
        'HashtableAst' {
            foreach ($kv in $node.KeyValuePairs) {
                if (-not (Test-NodeSafe $kv.Item1 ($depth + 1) $false)) { return $false }
                if (-not (Test-NodeSafe $kv.Item2 ($depth + 1) $true)) { return $false }
            }
            return $true
        }
        'BinaryExpressionAst' {
            return (Test-NodeSafe $node.Left ($depth + 1) $false) -and (Test-NodeSafe $node.Right ($depth + 1) $false)
        }
        'UnaryExpressionAst' {
            $tk = $node.TokenKind.ToString()
            if ($tk -notin @('Not','Exclaim','Bnot','Plus','Minus','Split','Join')) { return $false }
            return (Test-NodeSafe $node.Child ($depth + 1) $false)
        }
        'ConvertExpressionAst' {
            $tn = $node.Type.TypeName.FullName
            if (-not $safeTypes.Contains($tn)) { return $false }
            return (Test-NodeSafe $node.Child ($depth + 1) $false)
        }
        'TypeExpressionAst' {
            return $safeTypes.Contains($node.TypeName.FullName)
        }
        'ScriptBlockExpressionAst' {
            if (-not $allowScriptBlock) { return $false }
            return (Test-NodeSafe $node.ScriptBlock ($depth + 1) $false)
        }
        'TernaryExpressionAst' {
            return (Test-NodeSafe $node.Condition ($depth + 1) $false) -and (Test-NodeSafe $node.IfTrue ($depth + 1) $false) -and (Test-NodeSafe $node.IfFalse ($depth + 1) $false)
        }
        default {
            return $false
        }
    }
}

if (Test-NodeSafe $ast 0 $false) {
    [Console]::Out.Write('ALLOW')
} else {
    [Console]::Out.Write('DENY')
}
