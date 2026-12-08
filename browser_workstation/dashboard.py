"""Visible local status panel; refreshes use IPC only, never an AI model."""
from __future__ import annotations
import argparse
import json
import queue
import threading
import uuid
import time
from pathlib import Path
import tkinter as tk
from tkinter import ttk
from .ipc import PipeClient

class Dashboard:
    def __init__(self, root, pipe=None, config=None):
        self.root = root
        self.pipe = pipe
        self.config = Path(config) if config is not None else Path(__file__).resolve().parents[1] / 'state' / 'enrollment' / 'broker.json'
        self.client_id = 'dashboard-' + uuid.uuid4().hex
        self.updates = queue.Queue()
        self.busy = False
        self.next_refresh = time.monotonic() + 2
        root.title('XyFlow Browser')
        root.geometry('760x470')
        root.minsize(640, 390)
        root.configure(background='#101820')
        style = ttk.Style(root)
        style.theme_use('clam')
        style.configure('TFrame', background='#101820')
        style.configure('TLabel', background='#101820', foreground='#edf3f8', font=('Segoe UI',11))
        style.configure('TButton', font=('Segoe UI',11), padding=8)
        frame = ttk.Frame(root, padding=24); frame.pack(fill='both',expand=True)
        ttk.Label(frame,text='XyFlow Browser',font=('Segoe UI',19,'bold')).pack(anchor='w')
        ttk.Label(frame,text='Local connection status · no model usage for these checks').pack(anchor='w',pady=(5,16))
        self.state = tk.StringVar(value='Checking the local connection…')
        ttk.Label(frame,textvariable=self.state,font=('Segoe UI',14,'bold')).pack(anchor='w')
        self.details = tk.Text(frame,height=10,background='#192630',foreground='#e5edf3',
                               relief='flat',font=('Consolas',10),wrap='word')
        self.details.pack(fill='both',expand=True,pady=14)
        buttons = ttk.Frame(frame); buttons.pack(fill='x')
        for label,method in [('Refresh','status'),('Pause actions','pause'),('Resume actions','resume'),('Reconnect transport','reconnect')]:
            ttk.Button(buttons,text=label,command=lambda m=method:self.request(m)).pack(side='left',padx=(0,8))
        ttk.Button(frame,text='Upload settings',command=self.open_upload_settings).pack(anchor='w',pady=(8,0))
        self.note = tk.StringVar(value='Status checks do not start browser connections or approval prompts.')
        ttk.Label(frame,textvariable=self.note,wraplength=690).pack(anchor='w',pady=(14,0))
        root.after(100,self.poll)
        self.request('status')
    def open_upload_settings(self):
        from .upload_access import UploadPolicyError, show_gui
        try:
            show_gui(self.config, parent=self.root)
        except (UploadPolicyError, OSError) as error:
            self.note.set(error.message if isinstance(error, UploadPolicyError) else 'Upload settings could not be opened. No browser connection was changed.')
    def request(self,method):
        if self.busy:return
        self.busy=True
        self.next_refresh=time.monotonic()+5
        def worker():
            try:
                client=PipeClient(pipe_name=self.pipe,client_id=self.client_id)
                try: result=client.call(method,{})
                finally: client.close()
            except Exception:
                result={'ok':False,'error':{'code':'CONNECTION_UNAVAILABLE','message':'The local broker is not running or could not be reached.'}}
            self.updates.put((method,result))
        threading.Thread(target=worker,daemon=True).start()
    def poll(self):
        try:
            method,result=self.updates.get_nowait();self.busy=False
            if result.get('ok'):
                connection=result.get('browser_connection',{})
                transport=connection.get('transport','not_checked')
                gate=connection.get('connection_gate',{})
                phase=gate.get('state','idle')
                description={'pending':'waiting for Chrome Allow', 'connected':'Chrome connected',
                    'failed':'Chrome needs explicit reconnect'}.get(phase,'backend transport '+transport.replace('_',' '))
                if result.get('paused'):description='actions paused · '+description
                self.state.set('Local broker reachable — '+description)
                if method=='status':
                    self.note.set('Chrome approval is pending. Refresh does not open another request.' if phase=='pending' else
                        'The browser connection is live. Individual page actions still verify their outcomes.' if phase=='connected' else
                        'Status checks do not start connections. Existing Chrome can require Allow after reconnect.')
                if method!='status':self.note.set(method.capitalize()+' request returned. Checking current state…')
            else:
                self.state.set('Needs attention')
                self.note.set(result.get('error',{}).get('message','Operation failed'))
            safe={k:v for k,v in result.items() if k not in ('snapshot','pages','page','elements')}
            self.details.configure(state='normal');self.details.delete('1.0','end')
            self.details.insert('1.0',json.dumps(safe,indent=2));self.details.configure(state='disabled')
            if method!='status':self.request('status')
        except queue.Empty:pass
        if not self.busy and time.monotonic()>=self.next_refresh:
            self.request('status')
        self.root.after(250,self.poll)

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--pipe');parser.add_argument('--config',type=Path);args=parser.parse_args()
    root=tk.Tk();Dashboard(root,args.pipe,args.config);root.mainloop()
if __name__=='__main__':main()
