' Starts run_daily.ps1 without a console window and passes on its exit
' code, so Task Scheduler's "Last Run Result" shows a failed run.
' (conhost --headless hid the window but always returned 0.)
'
' Optional first argument: another script to run instead of run_daily.ps1.

Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

script = fso.BuildPath(fso.GetParentFolderName(WScript.ScriptFullName), "run_daily.ps1")
If WScript.Arguments.Count > 0 Then script = WScript.Arguments(0)

command = "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File """ & script & """"
WScript.Quit shell.Run(command, 0, True)
