"""Owned temporary UI for actual supported Windows-runtime acceptance."""
import argparse
import json
import os
from pathlib import Path
import tkinter as tk

parser = argparse.ArgumentParser()
parser.add_argument("--output", required=True)
parser.add_argument("--tag", required=True)
args = parser.parse_args()
output = Path(args.output).resolve()
root = tk.Tk()
root.title("XyFlow owned recovery test " + args.tag)
root.geometry("620x340")
state = {"count": 0, "modal_dismissed": 0, "pid": os.getpid(), "tag": args.tag}
def save():
    temporary = output.with_suffix(".tmp")
    temporary.write_text(json.dumps(state), encoding="utf-8")
    temporary.replace(output)
def increment():
    state["count"] += 1
    label.configure(text=f"Verified click count: {state['count']}")
    save()
def modal():
    dialog = tk.Toplevel(root)
    dialog.title("XyFlow owned test dialog " + args.tag)
    dialog.geometry("400x180")
    tk.Label(dialog, text="Synthetic ordinary dialog. No permissions or credentials.", wraplength=360).pack(pady=25)
    def done():
        state["modal_dismissed"] += 1
        save()
        dialog.destroy()
    tk.Button(dialog, text="Dismiss test dialog", command=done).pack(pady=10)
    dialog.transient(root)
tk.Label(root, text="XyFlow isolated desktop recovery acceptance", font=("Segoe UI", 15)).pack(pady=20)
tk.Label(root, text="This temporary window contains only synthetic test data.").pack()
label = tk.Label(root, text="Verified click count: 0", font=("Segoe UI", 13))
label.pack(pady=20)
tk.Button(root, text="Increment test counter once", command=increment, width=32).pack(pady=7)
tk.Button(root, text="Open ordinary test dialog", command=modal, width=32).pack(pady=7)
save()
root.after(600000, root.destroy)
root.mainloop()
