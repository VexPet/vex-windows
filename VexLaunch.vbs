' Desktop / manual launcher for Vex.
' Same guardian path as Startup VexPet.bat, but hidden (no console flash).
' If Vex is already running, signal him to come forward instead of starting a duplicate.
Option Explicit

Dim fso, sh, dir, save, lockFile, showFile, quitFile, pid, raw, f, wmi, col, p, running
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
save = sh.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\Vex"
If Not fso.FolderExists(save) Then fso.CreateFolder save
lockFile = save & "\pet.lock"
showFile = save & "\show.flag"
quitFile = save & "\quit.flag"

Function PidRunning(processId)
    Dim wmi2, col2, proc
    PidRunning = False
    On Error Resume Next
    If processId = "" Or processId = 0 Then Exit Function
    Set wmi2 = GetObject("winmgmts:\\.\root\cimv2")
    Set col2 = wmi2.ExecQuery("SELECT ProcessId FROM Win32_Process WHERE ProcessId=" & CLng(processId))
    For Each proc In col2
        PidRunning = True
        Exit For
    Next
    On Error GoTo 0
End Function

pid = 0
If fso.FileExists(lockFile) Then
    On Error Resume Next
    Set f = fso.OpenTextFile(lockFile, 1)
    raw = Trim(f.ReadAll)
    f.Close
    If IsNumeric(raw) Then pid = CLng(raw)
    On Error GoTo 0
End If

If PidRunning(pid) Then
    On Error Resume Next
    Set f = fso.CreateTextFile(showFile, True)
    f.Write CStr(Now)
    f.Close
    On Error GoTo 0
    WScript.Quit 0
End If

On Error Resume Next
If fso.FileExists(quitFile) Then fso.DeleteFile quitFile, True
On Error GoTo 0

' Hidden window (style 0), do not wait. watchdog.vbs starts the guardian.
sh.Run "wscript.exe //nologo """ & dir & "\watchdog.vbs""", 0, False
WScript.Quit 0
