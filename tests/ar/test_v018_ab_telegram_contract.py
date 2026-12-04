from pathlib import Path
import json, subprocess, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import yaml

ROOT=Path(__file__).resolve().parents[2]
CONFIGURATOR=ROOT/'tools/configure_llm_ar.py'

class H(BaseHTTPRequestHandler):
    model=''
    def log_message(self,*a): pass
    def sendj(self,n,obj):
        raw=json.dumps(obj).encode(); self.send_response(n); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw)
    def do_GET(self):
        if self.path=='/v1/models': self.sendj(200,{'data':[]})
        elif self.path=='/health': self.sendj(200,{'status':'ok','model_path':self.model})
        else: self.sendj(404,{})
    def do_POST(self):
        size=int(self.headers.get('Content-Length','0')); body=json.loads(self.rfile.read(size) or b'{}')
        self.sendj(200,{'choices':[{'message':{'role':'assistant','content':'OK'}}]}) if body.get('model')==self.model else self.sendj(500,{'detail':'wrong model'})

class Server:
    def __init__(self,model): self.model=model
    def __enter__(self):
        handler=type('RH',(H,),{'model':self.model}); self.s=ThreadingHTTPServer(('127.0.0.1',0),handler); self.t=threading.Thread(target=self.s.serve_forever,daemon=True); self.t.start(); self.url=f'http://127.0.0.1:{self.s.server_port}/v1'; return self
    def __exit__(self,*a): self.s.shutdown(); self.t.join(); self.s.server_close()

def run(*args): return subprocess.run([sys.executable,str(CONFIGURATOR),*args],cwd=ROOT,text=True,capture_output=True,timeout=30)

def test_a_and_b_different_hosts_and_empty_models_discovery(tmp_path):
    cfg=tmp_path/'config.yaml'
    with Server('/models/A-real') as a, Server('/models/B-real') as b:
        r=run('--auto','--non-interactive','--config',str(cfg),'--a-base-url',a.url,'--b-base-url',b.url,'--timeout','3')
    assert r.returncode==0, r.stdout+r.stderr
    data=yaml.safe_load(cfg.read_text())
    assert data['model']['default']=='/models/A-real'
    assert data['auxiliary']['compression']['model']=='/models/B-real'
    assert data['context']['llm_ar']['model_roles']=='A/R'
    assert 'v_context_length' not in data['context']['llm_ar']

def test_a_can_be_saved_while_b_is_offline(tmp_path):
    cfg=tmp_path/'config.yaml'
    with Server('/models/A-real') as a:
        r=run('--auto','--non-interactive','--config',str(cfg),'--a-base-url',a.url,'--b-base-url','http://127.0.0.1:9/v1','--timeout','1')
    assert r.returncode==3, r.stdout+r.stderr
    data=yaml.safe_load(cfg.read_text())
    assert data['model']['default']=='/models/A-real'
    assert not ((data.get('auxiliary') or {}).get('compression') or {}).get('model')
    status=json.loads((tmp_path/'.ar_model_setup_status.json').read_text())
    assert status['schema']=='llm_ar.model_setup.v0.2.8'
    assert status['configured_roles']==['A'] and status['pending_roles']==['R']

def test_legacy_v_cli_is_migrated_to_b_output(tmp_path):
    cfg=tmp_path/'config.yaml'
    with Server('/models/B-real') as b:
        r=run('--non-interactive','--role','b','--config',str(cfg),'--v-base-url',b.url,'--v-model-id','/models/B-real','--v-display-name','V model','--timeout','3')
    assert r.returncode==0, r.stdout+r.stderr
    data=yaml.safe_load(cfg.read_text())
    assert data['auxiliary']['compression']['ar_role']=='R'
    assert data['auxiliary']['compression']['display_name']=='B model'
    assert data['context']['llm_ar']['b_context_length']==1000000
    assert 'v_context_length' not in data['context']['llm_ar']

def test_installer_requires_messaging_extra_and_seals_lazy_installs():
    text=(ROOT/'tools/install_protected_macos.sh').read_text()
    assert 'sync --locked --no-dev --extra messaging' in text
    assert 'pip install "$INSTALL_DIR[messaging]"' in text
    assert 'HERMES_DISABLE_LAZY_INSTALLS=1' in text
    assert 'TelegramAdapter' in text and 'telegram.__version__ == "22.6"' in text

def test_presets_have_no_personal_machine_values():
    text=(ROOT/'LLM_AR_SERVER_PRESETS.json').read_text()
    assert '192.168.' not in text and '/Users/example/' not in text
    data=json.loads(text); assert data['profiles']==[]


def test_installer_journals_new_model_status() -> None:
    installer = (ROOT / "tools" / "install_protected_macos.sh").read_text(encoding="utf-8")
    assert 'backup_file_state model-status "$status_path"' in installer
    assert 'restore_interrupted_file "$rollback_dir" model-status' in installer
    assert 'MODEL_STATUS_BACKUP' in installer
    assert '.ar_model_setup_status.json' in installer


def test_protected_gateway_service_inherits_sealed_runtime() -> None:
    installer = (ROOT / "tools" / "install_protected_macos.sh").read_text(encoding="utf-8")
    gateway = (ROOT / "hermes_cli" / "gateway.py").read_text(encoding="utf-8")
    assert 'HERMES_DISABLE_LAZY_INSTALLS=1' in installer
    assert 'refresh_loaded_runtime_gateway' in installer
    assert 'launchctl kickstart -k' in installer
    assert '<key>HERMES_DISABLE_LAZY_INSTALLS</key>' in gateway
    assert '<key>HERMES_WORKSPACE</key>' in gateway


def test_unified_model_entrypoint_is_packaged() -> None:
    assert not (ROOT / "tools/legacy_launchers").exists()
    shell = (ROOT / "LLM_AR.command").read_text(encoding="utf-8")
    commands = (ROOT / "hermes_cli" / "ar_commands.py").read_text(encoding="utf-8")
    assert "hermes ar menu" in shell
    assert "設定模型（LLM A／LLM R／vision）" in commands
    assert 'choices=["A", "R", "vision", "a", "r"]' in commands

def test_v019_active_package_version_and_transaction_schema():
    installer = (ROOT / "tools" / "install_protected_macos.sh").read_text(encoding="utf-8")
    plugin = yaml.safe_load((ROOT / "plugins" / "context_engine" / "llm_ar" / "plugin.yaml").read_text())
    manifest = json.loads((ROOT / "LLM_AR_MANIFEST.json").read_text(encoding="utf-8"))
    # Invariant: installer VERSION tracks the package architecture version.
    assert f'VERSION="{manifest["ar_version"]}"' in installer
    assert "llm_ar.install.transaction.v0.2.8" in installer
    assert plugin["version"] == "0.2.8"

