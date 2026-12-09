"""Local masked credential setup helper for KYARA.

Stores API keys in Windows Credential Manager through the existing
``credman.write(name, "kyara", secret)`` interface.

Secrets are never printed, logged, written to disk or transmitted. The entry
field is masked, cleared immediately after a save attempt, and only the
credential name plus a success/failure status is ever shown.
"""

from __future__ import annotations

import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import credman  # noqa: E402

CREDENTIALS = ("kyara-openai", "kyara-gemini-1", "kyara-gemini-2")
MIN_LEN = 20


def save_credential(name: str, secret: str) -> dict:
    """Store one credential and return status only — never the secret."""
    if name not in CREDENTIALS:
        return {"ok": False, "name": name, "status": "unknown credential name"}
    if not secret:
        return {"ok": False, "name": name, "status": "nothing entered — not saved"}
    if len(secret) < MIN_LEN:
        return {
            "ok": False,
            "name": name,
            "status": f"too short ({len(secret)} chars) — not saved",
        }
    result = credman.write(name, "kyara", secret)
    if result.get("ok"):
        return {"ok": True, "name": name, "status": "saved to Windows Credential Manager"}
    return {"ok": False, "name": name, "status": "save failed"}


class CredentialSetup(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("KYARA — Secure Credential Setup")
        self.geometry("460x230")
        self.resizable(False, False)

        frame = ttk.Frame(self, padding=16)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="Credential").grid(row=0, column=0, sticky="w", pady=(0, 6))
        self.name_var = tk.StringVar(value=CREDENTIALS[0])
        self.name_box = ttk.Combobox(
            frame,
            textvariable=self.name_var,
            values=list(CREDENTIALS),
            state="readonly",
            width=32,
        )
        self.name_box.grid(row=0, column=1, sticky="ew", pady=(0, 6))

        ttk.Label(frame, text="API key").grid(row=1, column=0, sticky="w", pady=(0, 6))
        self.secret_var = tk.StringVar()
        self.secret_entry = ttk.Entry(
            frame, textvariable=self.secret_var, show="\u2022", width=34
        )
        self.secret_entry.grid(row=1, column=1, sticky="ew", pady=(0, 6))
        self.secret_entry.bind("<Return>", lambda _event: self.on_save())

        buttons = ttk.Frame(frame)
        buttons.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(4, 8))
        ttk.Button(buttons, text="Paste", command=self.on_paste).pack(side="left")
        ttk.Button(buttons, text="Save", command=self.on_save).pack(side="left", padx=6)
        ttk.Button(buttons, text="Clear", command=self.on_clear).pack(side="left")

        self.status_var = tk.StringVar(value="Ready.")
        self.status_label = ttk.Label(frame, textvariable=self.status_var, wraplength=410)
        self.status_label.grid(row=3, column=0, columnspan=2, sticky="w")

        frame.columnconfigure(1, weight=1)
        self.secret_entry.focus_set()

    def on_paste(self) -> None:
        try:
            clipboard = self.clipboard_get()
        except tk.TclError:
            self.status_var.set("Clipboard is empty.")
            return
        self.secret_var.set(clipboard.strip())
        self.status_var.set("Pasted. Press Save to store.")

    def on_clear(self) -> None:
        self.secret_var.set("")
        self.status_var.set("Cleared.")
        self.secret_entry.focus_set()

    def on_save(self) -> None:
        name = self.name_var.get()
        secret = self.secret_var.get().strip()
        outcome = save_credential(name, secret)
        self.secret_var.set("")
        self.secret_entry.focus_set()
        prefix = "OK" if outcome["ok"] else "FAILED"
        self.status_var.set(f"{prefix} — {outcome['name']}: {outcome['status']}")


def main() -> int:
    app = CredentialSetup()
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
