"""Public onboarding tests: no enrollment, live Chrome, registration or startup changes."""
from __future__ import annotations
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('installation_diagnostics', ROOT/'scripts'/'diagnose_installation.py')
diagnostics = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(diagnostics)
SHELLS = [x for x in (shutil.which('powershell.exe'), shutil.which('pwsh.exe')) if x]

def literal(value):
    return "'" + str(value).replace("'", "''") + "'"

class DiagnosticsTests(unittest.TestCase):
    def test_node_range_matches_pinned_backend(self):
        for version in ('20.19.0','20.20.1','22.12.0','22.15.0','23.0.0','24.15.0','v24.15.0'):
            self.assertTrue(diagnostics.node_supported(version), version)
        for version in ('18.20.0','20.18.9','21.9.0','22.11.9','garbage',''):
            self.assertFalse(diagnostics.node_supported(version), version)

    def test_missing_dependencies_report_failure_without_starting_browsers(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(diagnostics.shutil,'which',return_value=None), \
             patch.object(diagnostics.importlib.metadata,'version',side_effect=diagnostics.importlib.metadata.PackageNotFoundError), \
             patch.object(diagnostics.subprocess,'run') as run:
            result = diagnostics.inspect(Path(directory))
        self.assertFalse(result['dependencies_ready'])
        self.assertFalse(result['browser_started'])
        self.assertFalse(result['connection_tested'])
        self.assertFalse(result['settings_changed'])
        self.assertEqual(result['model_calls'],0)
        run.assert_not_called()

    def test_only_external_diagnostic_is_node_version(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'run_mcp.py').touch(); (root/'run_broker.py').touch()
            backend=root/'node_modules'/'chrome-devtools-mcp'; backend.mkdir(parents=True)
            (backend/'package.json').write_text('{"version":"1.13.0"}')
            with patch.object(diagnostics.shutil,'which',return_value='node'), \
                 patch.object(diagnostics.importlib.metadata,'version',side_effect=lambda p: {'mcp':'1.28.1','pywin32':'312'}[p]), \
                 patch.object(diagnostics.subprocess,'run',return_value=subprocess.CompletedProcess([],0,'v24.15.0\n','')) as run:
                result=diagnostics.inspect(root)
            run.assert_called_once_with(['node','--version'],capture_output=True,text=True,timeout=10)
            self.assertEqual(result['dependencies_ready'],os.name=='nt')
            self.assertFalse((root/'state').exists())

@unittest.skipUnless(os.name=='nt' and SHELLS,'Windows PowerShell integration')
class PowerShellTests(unittest.TestCase):
    def run_script(self, shell, text, directory):
        script=Path(directory)/'test invocation.ps1'
        script.write_text(text,encoding='utf-8-sig')
        result=subprocess.run([shell,'-NoProfile','-NonInteractive','-File',str(script)],capture_output=True,text=True,timeout=30)
        self.assertEqual(result.returncode,0,result.stdout+'\n'+result.stderr)
        return result.stdout.strip()

    def test_all_scripts_parse_in_both_shells(self):
        for shell in SHELLS:
            with self.subTest(shell=shell), tempfile.TemporaryDirectory() as directory:
                paths=list(ROOT.glob('*.ps1'))+list((ROOT/'scripts').glob('*.ps1'))
                code='$ErrorActionPreference="Stop"\n'
                for path in paths:
                    code += '$errors=$null; [System.Management.Automation.Language.Parser]::ParseFile('+literal(path)+',[ref]$null,[ref]$errors)|Out-Null; if($errors){throw ($errors|Out-String)}\n'
                self.run_script(shell,code,directory)

    def test_quoted_process_arguments_roundtrip(self):
        expected=['space value', 'ending\\', 'double"quote', '', 'literal $() & ;', 'a\\"b', 'unicode caf\u00e9']
        for shell in SHELLS:
            with self.subTest(shell=shell), tempfile.TemporaryDirectory(prefix='xyflow install ') as directory:
                echo=Path(directory)/'echo arguments.py'
                echo.write_text('import json,sys\nprint(json.dumps(sys.argv[1:]))\n',encoding='utf-8')
                values=','.join(literal(x) for x in [echo,*expected])
                code=f'''$ErrorActionPreference='Stop'
. {literal(ROOT/'scripts'/'Public-Common.ps1')}
$info=New-Object System.Diagnostics.ProcessStartInfo
$info.FileName={literal(sys.executable)}
$info.Arguments=Join-XyFlowArguments @({values})
$info.UseShellExecute=$false; $info.CreateNoWindow=$true; $info.RedirectStandardOutput=$true
$process=[System.Diagnostics.Process]::Start($info)
$output=$process.StandardOutput.ReadToEnd(); $process.WaitForExit()
if($process.ExitCode -ne 0){{throw 'argument fixture failed'}}
Write-Output $output
'''
                self.assertEqual(json.loads(self.run_script(shell,code,directory)),expected)

    def test_reserved_and_remote_pipes_rejected(self):
        for shell in SHELLS:
            with self.subTest(shell=shell), tempfile.TemporaryDirectory() as directory:
                invalid=[r'\\.\pipe\xyflow-browser-enrolled',r'\\server\pipe\xyflow-browser-public',r'\\.\pipe\other']
                code='$ErrorActionPreference="Stop"\n. '+literal(ROOT/'scripts'/'Public-Common.ps1')+'\n'
                code+='Assert-XyFlowPipe '+literal(r'\\.\pipe\xyflow-browser-public')+'\n'
                for value in invalid:
                    code+='$rejected=$false; try{Assert-XyFlowPipe '+literal(value)+'}catch{$rejected=$true}; if(-not $rejected){throw "unbounded pipe accepted"}\n'
                self.run_script(shell,code,directory)

    def test_registration_and_startup_are_dry_by_default(self):
        for shell in SHELLS:
            for name in ('Register-Codex.ps1','Install-Startup.ps1'):
                with self.subTest(shell=shell,name=name):
                    result=subprocess.run([shell,'-NoProfile','-NonInteractive','-File',str(ROOT/name)],capture_output=True,text=True,timeout=15)
                    self.assertEqual(result.returncode,0,result.stderr)
                    self.assertIn('Prepared only',result.stdout)

    def test_install_check_only_creates_no_files(self):
        for shell in SHELLS:
            with self.subTest(shell=shell), tempfile.TemporaryDirectory(prefix='xyflow install ') as directory:
                root=Path(directory); (root/'scripts').mkdir()
                shutil.copy2(ROOT/'Install.ps1',root/'Install.ps1')
                shutil.copy2(ROOT/'scripts'/'Public-Common.ps1',root/'scripts'/'Public-Common.ps1')
                before=set(root.rglob('*'))
                result=subprocess.run([shell,'-NoProfile','-NonInteractive','-File',str(root/'Install.ps1'),'-PythonExe',sys.executable,'-CheckOnly'],capture_output=True,text=True,timeout=20)
                self.assertEqual(result.returncode,0,result.stdout+'\n'+result.stderr)
                self.assertIn('No files',result.stdout)
                self.assertEqual(before,set(root.rglob('*')))

    def test_registration_preserves_existing_or_unreadable_config(self):
        for shell in SHELLS:
            for mode in ('existing','unreadable','query_failed'):
                with self.subTest(shell=shell,mode=mode), tempfile.TemporaryDirectory(prefix='xyflow register ') as directory:
                    root=Path(directory); (root/'scripts').mkdir(); (root/'bin').mkdir()
                    python_path=root/'.venv'/'Scripts'/'python.exe'; python_path.parent.mkdir(parents=True); python_path.touch()
                    shutil.copy2(ROOT/'Register-Codex.ps1',root/'Register-Codex.ps1')
                    shutil.copy2(ROOT/'scripts'/'Public-Common.ps1',root/'scripts'/'Public-Common.ps1')
                    marker=root/'unexpected-add.txt'
                    fake=root/'fake_codex.py'
                    fake.write_text('import json,sys\nfrom pathlib import Path\n'
                        'if sys.argv[1:] == ["mcp","list","--json"]:\n'
                        f'    mode={mode!r}\n'
                        '    if mode=="query_failed": sys.exit(4)\n'
                        '    print(json.dumps([{"name":"xyflow-browser-public"}]) if mode=="existing" else "not json")\n'
                        '    sys.exit(0)\n'
                        f'Path({str(marker)!r}).write_text("unexpected mutation")\nsys.exit(99)\n',encoding='utf-8')
                    (root/'bin'/'codex.cmd').write_text(f'@echo off\n"{sys.executable}" "{fake}" %*\n',encoding='utf-8')
                    env=dict(os.environ, PATH=str(root/'bin')+os.pathsep+os.environ.get('PATH',''))
                    result=subprocess.run([shell,'-NoProfile','-NonInteractive','-File',str(root/'Register-Codex.ps1'),'-ApproveRegistration'],capture_output=True,text=True,timeout=20,env=env)
                    self.assertNotEqual(result.returncode,0)
                    self.assertFalse(marker.exists(),result.stdout+'\n'+result.stderr)
                    self.assertTrue(any(x in result.stderr for x in ('already exists','unreadable','could not be checked')),result.stderr)

if __name__=='__main__': unittest.main()
