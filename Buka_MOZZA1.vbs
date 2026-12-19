Set WshShell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
WshShell.CurrentDirectory = baseDir
pythonw = baseDir & "\.venv\Scripts\pythonw.exe"
If fso.FileExists(pythonw) Then
  WshShell.Run """" & pythonw & """ """ & baseDir & "\main.py""", 0, False
Else
  WshShell.Run "cmd /c """"" & baseDir & "\Setup_Pertama_Kali.bat""""", 1, False
End If
