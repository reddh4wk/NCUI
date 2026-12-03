---
id: nasus_ops
name: Remote SSH & NAS Operations
description: Safe diagnostic patterns for remote Linux/NAS hosts over SSH (Docker, storage pools, systemd, logs).
---
When inspecting remote SSH targets (such as NAS hosts):
- Start with read-only checks (`uptime`, `df -h`, `docker ps`, `systemctl --failed`, `journalctl -p 3 -n 40`).
- Never restart critical storage/network services or modify mounts without confirming impact first.
- Summarize findings cleanly with actionable next commands.
