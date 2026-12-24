"""Persistent Windows UI Automation (UIA) COM bridge for modern desktop apps (H4 & H5).

Works on Chrome, Edge, VS Code, Electron, Slack, Windows 11 Notepad, Calculator, and
File Explorer using Windows' built-in .NET UIAutomationClient without requiring any
third-party Python packages.

Security invariants:
- Controls where `Current.IsPassword` is True are NEVER read, NEVER patterned, and
  NEVER serialized over the wire; only their bounding boxes are returned locally in
  `secure_regions` so overlays and pixel clicks can stay out of them.
- Every request has a strict timeout and structured error result.
- If the worker exits unexpectedly, it restarts cleanly on the next call.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from .win32_types import is_windows

# Embedded PowerShell JSON-lines server keeping UIAutomation COM loaded across calls.
_UIA_WORKER_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class DeskPilotWin32 {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern bool IsWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
}
"@

function Normalize-Role($ctrlType) {
    if ($null -eq $ctrlType) { return "element" }
    $prog = ""
    try { $prog = [string]$ctrlType.ProgrammaticName } catch { return "element" }
    $name = $prog -replace '^ControlType\.', ''
    switch ($name.ToLowerInvariant()) {
        "button" { return "button" }
        "edit" { return "textfield" }
        "document" { return "document" }
        "combobox" { return "combobox" }
        "checkbox" { return "checkbox" }
        "radiobutton" { return "radio" }
        "hyperlink" { return "link" }
        "listitem" { return "listitem" }
        "list" { return "list" }
        "menuitem" { return "menuitem" }
        "menu" { return "menu" }
        "tabitem" { return "tab" }
        "treeitem" { return "treeitem" }
        "text" { return "label" }
        "window" { return "window" }
        "pane" { return "pane" }
        "toolbar" { return "toolbar" }
        "scrollbar" { return "scrollbar" }
        default { return $name.ToLowerInvariant() }
    }
}

function Find-ByRuntimeId($root, $rtId) {
    if ($null -eq $rtId -or $rtId.Count -eq 0) { return $null }
    $target = [string]::Join(",", $rtId)
    $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
    $stack = New-Object System.Collections.Generic.Stack[object]
    $stack.Push($root)
    $visited = 0
    while ($stack.Count -gt 0 -and $visited -lt 2500) {
        $el = $stack.Pop()
        $visited++
        try {
            $cur = $el.Current
            if ($cur.IsPassword) { continue }
            $idArr = $el.GetRuntimeId()
            if ($null -ne $idArr -and ([string]::Join(",", $idArr) -eq $target)) {
                return $el
            }
            $child = $walker.GetFirstChild($el)
            while ($null -ne $child) {
                $stack.Push($child)
                $child = $walker.GetNextSibling($child)
            }
        } catch {
            continue
        }
    }
    return $null
}

function Snapshot-Tree($hwndInt, $originX, $originY, $maxItems, $maxDepth) {
    $hwnd = [IntPtr]::new([long]$hwndInt)
    if ($hwnd -eq [IntPtr]::Zero) {
        $hwnd = [DeskPilotWin32]::GetForegroundWindow()
    }
    if ($hwnd -eq [IntPtr]::Zero -or -not [DeskPilotWin32]::IsWindow($hwnd)) {
        return @{ ok = $false; code = "hwnd_invalid"; error = "target window handle is invalid or closed" }
    }
    try {
        $root = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
    } catch {
        return @{ ok = $false; code = "com_error"; error = ("FromHandle failed: " + $_.Exception.Message) }
    }
    $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
    $elements = New-Object System.Collections.Generic.List[object]
    $runtimeIds = @{}
    $secureRegions = New-Object System.Collections.Generic.List[object]

    $queue = New-Object System.Collections.Generic.Queue[object]
    $queue.Enqueue(@{ el = $root; depth = 0; dialog = "" })

    $focusedEl = $null
    try { $focusedEl = [System.Windows.Automation.AutomationElement]::FocusedElement } catch { $focusedEl = $null }
    $focusedRt = ""
    if ($null -ne $focusedEl) {
        try { $focusedRt = [string]::Join(",", $focusedEl.GetRuntimeId()) } catch { $focusedRt = "" }
    }

    $nextId = 1
    $visited = 0
    $noiseNames = @("dropshadowtop","dropshadowbottom","dropshadowleft","dropshadowright","non client input sink window","appwindow custom title bar","msodocktop","msodockbottom","msodockleft","msodockright","business bar")
    while ($queue.Count -gt 0 -and $elements.Count -lt $maxItems -and $visited -lt 3000) {
        $node = $queue.Dequeue()
        $el = $node.el
        $depth = [int]$node.depth
        $dialogCtx = [string]$node.dialog
        $visited++

        try {
            $cur = $el.Current
            $rect = $cur.BoundingRectangle
            $hasRect = (-not [double]::IsInfinity($rect.Left) -and -not [double]::IsNaN($rect.Left) -and $rect.Width -gt 0 -and $rect.Height -gt 0)

            # SECURITY INVARIANT: Never read text/value or traverse descendants of password controls.
            if ($cur.IsPassword) {
                if ($hasRect) {
                    $secureRegions.Add(@(
                        [int][Math]::Round($rect.Left - $originX),
                        [int][Math]::Round($rect.Top - $originY),
                        [int][Math]::Round($rect.Width),
                        [int][Math]::Round($rect.Height)
                    ))
                }
                continue
            }

            $role = Normalize-Role $cur.ControlType
            $name = ""
            if ($null -ne $cur.Name) {
                $name = ([string]$cur.Name).Trim()
                if ($name.Length -gt 240) { $name = $name.Substring(0, 240) }
            }
            $helpText = ""
            try {
                if ($null -ne $cur.HelpText) {
                    $helpText = ([string]$cur.HelpText).Trim()
                    if ($helpText.Length -gt 240) { $helpText = $helpText.Substring(0, 240) }
                }
            } catch {}

            $nextDialog = $dialogCtx
            if ($role -eq "window" -and $depth -gt 0 -and $name -ne "") {
                $nextDialog = $name
            }

            $isOffscreen = $false
            try { $isOffscreen = [bool]$cur.IsOffscreen } catch {}

            if ($depth -gt 0 -and $hasRect -and -not $isOffscreen) {
                $isNoise = ($name -ne "" -and $noiseNames -contains $name.ToLowerInvariant())
                $interesting = ($role -in @("button","textfield","document","combobox","checkbox","radio","link","listitem","menuitem","tab","treeitem"))
                if (-not $isNoise -and ($interesting -or ($name -ne "" -and $depth -le 3))) {
                    $rtArr = $null
                    $rtStr = ""
                    try {
                        $rtArr = $el.GetRuntimeId()
                        if ($null -ne $rtArr) { $rtStr = [string]::Join(",", $rtArr) }
                    } catch {}

                    $item = [ordered]@{
                        id = $nextId
                        role = $role
                        bounds = @(
                            [int][Math]::Round($rect.Left - $originX),
                            [int][Math]::Round($rect.Top - $originY),
                            [int][Math]::Round($rect.Width),
                            [int][Math]::Round($rect.Height)
                        )
                        enabled = [bool]$cur.IsEnabled
                        focused = ($focusedRt -ne "" -and $rtStr -eq $focusedRt)
                    }
                    if ($name -ne "") { $item["name"] = $name }
                    if ($helpText -ne "") { $item["tooltip"] = $helpText }
                    if ($nextDialog -ne "") { $item["dialog_context"] = $nextDialog }

                    $elements.Add($item)
                    if ($null -ne $rtArr) {
                        $runtimeIds[[string]$nextId] = @($rtArr)
                    }
                    $nextId++
                }
            }

            if ($depth -lt $maxDepth) {
                $child = $walker.GetFirstChild($el)
                while ($null -ne $child) {
                    $queue.Enqueue(@{ el = $child; depth = ($depth + 1); dialog = $nextDialog })
                    $child = $walker.GetNextSibling($child)
                }
            }
        } catch {
            continue
        }
    }

    return @{
        ok = $true
        hwnd = [long]$hwnd
        elements = $elements.ToArray()
        runtime_ids = $runtimeIds
        secure_regions = $secureRegions.ToArray()
    }
}

function Execute-Pattern($hwndInt, $rtId, $action, $value) {
    $hwnd = [IntPtr]::new([long]$hwndInt)
    if ($hwnd -eq [IntPtr]::Zero) {
        $hwnd = [DeskPilotWin32]::GetForegroundWindow()
    }
    if ($hwnd -eq [IntPtr]::Zero -or -not [DeskPilotWin32]::IsWindow($hwnd)) {
        return @{ ok = $false; code = "hwnd_invalid"; error = "target window handle is invalid or closed" }
    }
    try {
        $root = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
    } catch {
        return @{ ok = $false; code = "com_error"; error = ("FromHandle failed: " + $_.Exception.Message) }
    }
    $el = Find-ByRuntimeId $root $rtId
    if ($null -eq $el) {
        return @{ ok = $false; code = "element_stale"; error = "element is no longer present in UIA tree" }
    }
    try {
        if ($el.Current.IsPassword) {
            return @{ ok = $false; code = "secure_field_blocked"; error = "password controls cannot be automated" }
        }
        if (-not $el.Current.IsEnabled) {
            return @{ ok = $false; code = "element_disabled"; error = "element is disabled" }
        }
    } catch {
        return @{ ok = $false; code = "element_stale"; error = $_.Exception.Message }
    }

    if ($action -eq "focus") {
        try {
            $el.SetFocus()
            return @{ ok = $true; pattern = "SetFocus" }
        } catch {
            return @{ ok = $false; code = "pattern_unsupported"; error = $_.Exception.Message }
        }
    }

    if ($action -eq "set_value") {
        $vp = $null
        if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) {
            try {
                if ($vp.Current.IsReadOnly) {
                    return @{ ok = $false; code = "read_only"; error = "ValuePattern is read-only" }
                }
                $vp.SetValue([string]$value)
                return @{ ok = $true; pattern = "ValuePattern.SetValue" }
            } catch {
                return @{ ok = $false; code = "com_error"; error = $_.Exception.Message }
            }
        }
        return @{ ok = $false; code = "pattern_unsupported"; error = "element does not support ValuePattern" }
    }

    if ($action -eq "invoke") {
        $inv = $null
        if ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$inv)) {
            try { $inv.Invoke(); return @{ ok = $true; pattern = "InvokePattern" } } catch { return @{ ok = $false; code = "com_error"; error = $_.Exception.Message } }
        }
        $tog = $null
        if ($el.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$tog)) {
            try { $tog.Toggle(); return @{ ok = $true; pattern = "TogglePattern" } } catch { return @{ ok = $false; code = "com_error"; error = $_.Exception.Message } }
        }
        $sel = $null
        if ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$sel)) {
            try { $sel.Select(); return @{ ok = $true; pattern = "SelectionItemPattern" } } catch { return @{ ok = $false; code = "com_error"; error = $_.Exception.Message } }
        }
        $exp = $null
        if ($el.TryGetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$exp)) {
            try {
                $st = $exp.Current.ExpandCollapseState
                if ($st -eq [System.Windows.Automation.ExpandCollapseState]::Collapsed) { $exp.Expand() } else { $exp.Collapse() }
                return @{ ok = $true; pattern = "ExpandCollapsePattern" }
            } catch { return @{ ok = $false; code = "com_error"; error = $_.Exception.Message } }
        }
        return @{ ok = $false; code = "pattern_unsupported"; error = "no invoke/toggle/select/expand pattern" }
    }

    return @{ ok = $false; code = "invalid_action"; error = ("unknown action: " + $action) }
}

Write-Output (@{ ok = $true; status = "ready" } | ConvertTo-Json -Compress)
while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    if ($line.Trim() -eq "") { continue }
    try {
        $req = $line | ConvertFrom-Json
        $op = [string]$req.op
        if ($op -eq "quit") {
            Write-Output (@{ ok = $true; status = "bye" } | ConvertTo-Json -Compress)
            break
        } elseif ($op -eq "snapshot") {
            $res = Snapshot-Tree $req.hwnd $req.origin_x $req.origin_y $req.max_items $req.max_depth
            Write-Output ($res | ConvertTo-Json -Depth 6 -Compress)
        } elseif ($op -eq "action") {
            $res = Execute-Pattern $req.hwnd $req.runtime_id $req.action $req.value
            Write-Output ($res | ConvertTo-Json -Depth 4 -Compress)
        } else {
            Write-Output (@{ ok = $false; code = "unknown_op"; error = $op } | ConvertTo-Json -Compress)
        }
    } catch {
        Write-Output (@{ ok = $false; code = "worker_error"; error = $_.Exception.Message } | ConvertTo-Json -Compress)
    }
}
"""


class UiaBridgeError(RuntimeError):
    """Structured error raised or returned by the persistent UIA bridge."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class UiaSnapshot:
    """Sanitized accessibility snapshot plus local-only secure regions."""

    hwnd: int
    elements: list[dict[str, Any]]
    secure_regions: list[tuple[int, int, int, int]]
    runtime_ids: dict[int, list[int]]
    source: str = "uia"


@dataclass
class UiaBridge:
    """Manages a persistent PowerShell UIAutomation COM worker with strict timeouts and auto-restart."""

    timeout_s: float = 8.0
    _proc: subprocess.Popen[str] | None = field(default=None, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _runtime_ids: dict[int, list[int]] = field(default_factory=dict, init=False, repr=False)
    _last_hwnd: int = field(default=0, init=False, repr=False)

    def _start_locked(self) -> subprocess.Popen[str]:
        if not is_windows():
            raise UiaBridgeError("uia_unavailable", "Windows UI Automation is only available on Windows")
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", _UIA_WORKER_SCRIPT],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert proc.stdout is not None
        ready_line = self._readline_with_timeout(proc, self.timeout_s)
        if not ready_line:
            stderr_msg = proc.stderr.read().strip() if proc.stderr else ""
            self._terminate_proc(proc)
            raise UiaBridgeError("uia_startup_failed", stderr_msg or "worker exited before ready signal")
        try:
            ready = json.loads(ready_line)
        except json.JSONDecodeError as exc:
            self._terminate_proc(proc)
            raise UiaBridgeError("uia_startup_failed", f"invalid ready JSON: {exc}") from exc
        if not ready.get("ok"):
            self._terminate_proc(proc)
            raise UiaBridgeError("uia_startup_failed", str(ready))
        self._proc = proc
        return proc

    @staticmethod
    def _readline_with_timeout(proc: subprocess.Popen[str], timeout_s: float) -> str:
        result: list[str] = []

        def _reader() -> None:
            assert proc.stdout is not None
            result.append(proc.stdout.readline())

        t = threading.Thread(target=_reader, daemon=True)
        t.start()
        t.join(timeout=timeout_s)
        if t.is_alive():
            raise UiaBridgeError("uia_timeout", f"UIA worker exceeded {timeout_s:.1f}s timeout")
        return result[0] if result else ""

    @staticmethod
    def _terminate_proc(proc: subprocess.Popen[str] | None) -> None:
        if proc is None:
            return
        try:
            proc.kill()
            proc.wait(timeout=1.5)
        except Exception:
            pass

    def _rpc(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            proc = self._start_locked()
            assert proc.stdin is not None
            try:
                proc.stdin.write(json.dumps(payload) + "\n")
                proc.stdin.flush()
                line = self._readline_with_timeout(proc, self.timeout_s)
            except UiaBridgeError:
                self._terminate_proc(self._proc)
                self._proc = None
                raise
            except OSError as exc:
                self._terminate_proc(self._proc)
                self._proc = None
                raise UiaBridgeError("uia_pipe_error", str(exc)) from exc

            if not line:
                stderr_msg = proc.stderr.read().strip() if proc.stderr else ""
                self._terminate_proc(self._proc)
                self._proc = None
                raise UiaBridgeError("uia_worker_crashed", stderr_msg or "EOF from UIA worker")

            try:
                return dict(json.loads(line))
            except json.JSONDecodeError as exc:
                raise UiaBridgeError("uia_bad_json", f"malformed worker response: {exc}") from exc

    def snapshot(
        self,
        hwnd: int = 0,
        *,
        origin: tuple[int, int] = (0, 0),
        max_items: int = 150,
        max_depth: int = 10,
    ) -> UiaSnapshot:
        """Capture a sanitized UIA control-view snapshot for `hwnd` (0 = foreground window)."""
        ox, oy = origin
        resp = self._rpc(
            {
                "op": "snapshot",
                "hwnd": int(hwnd),
                "origin_x": int(ox),
                "origin_y": int(oy),
                "max_items": max(1, min(300, int(max_items))),
                "max_depth": max(1, min(20, int(max_depth))),
            }
        )
        if not resp.get("ok"):
            raise UiaBridgeError(str(resp.get("code", "uia_error")), str(resp.get("error", "snapshot failed")))

        raw_elements = list(resp.get("elements", []))
        raw_rt = dict(resp.get("runtime_ids", {}))
        raw_sec = list(resp.get("secure_regions", []))
        rt_map: dict[int, list[int]] = {}
        for k, v in raw_rt.items():
            try:
                rt_map[int(k)] = [int(x) for x in v]
            except (TypeError, ValueError):
                continue
        sec_list: list[tuple[int, int, int, int]] = []
        for s in raw_sec:
            if isinstance(s, list) and len(s) == 4:
                sec_list.append((int(s[0]), int(s[1]), int(s[2]), int(s[3])))

        self._runtime_ids = rt_map
        self._last_hwnd = int(resp.get("hwnd", hwnd))
        return UiaSnapshot(
            hwnd=self._last_hwnd,
            elements=raw_elements,
            secure_regions=sec_list,
            runtime_ids=rt_map,
            source="uia",
        )

    def perform_pattern(
        self,
        element_id: int,
        action: str,
        *,
        value: str = "",
        hwnd: int | None = None,
    ) -> dict[str, Any]:
        """Run `invoke`, `set_value`, or `focus` on a previously snapped `@id` via UIA patterns."""
        rt_id = self._runtime_ids.get(int(element_id))
        if not rt_id:
            return {"ok": False, "code": "element_stale", "detail": f"no cached UIA runtime_id for @{element_id}"}
        target_hwnd = self._last_hwnd if hwnd is None else int(hwnd)
        try:
            resp = self._rpc(
                {
                    "op": "action",
                    "hwnd": target_hwnd,
                    "runtime_id": rt_id,
                    "action": action,
                    "value": value,
                }
            )
        except UiaBridgeError as exc:
            return {"ok": False, "code": exc.code, "detail": exc.message}

        if resp.get("ok"):
            return {"ok": True, "detail": f"uia:{resp.get('pattern', action)}"}
        return {
            "ok": False,
            "code": str(resp.get("code", "uia_error")),
            "detail": str(resp.get("error", "pattern action failed")),
        }

    def close(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            if proc is not None and proc.poll() is None:
                try:
                    assert proc.stdin is not None
                    proc.stdin.write('{"op":"quit"}\n')
                    proc.stdin.flush()
                    proc.wait(timeout=1.0)
                except Exception:
                    self._terminate_proc(proc)
