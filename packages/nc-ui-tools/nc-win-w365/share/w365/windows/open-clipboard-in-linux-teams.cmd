@echo off
powershell.exe -NoProfile -WindowStyle Hidden -Command "$u = (Get-Clipboard -Raw).Trim(); if ($u) { [IO.File]::WriteAllText(('\\tsclient\bridge\clip_' + [guid]::NewGuid().ToString('N') + '.url'), $u, [Text.UTF8Encoding]::new($false)) }"
