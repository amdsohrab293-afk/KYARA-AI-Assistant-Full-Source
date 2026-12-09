' Kyara AI Assistant - Silent Background Launcher
' Starts the Kyara service and watchdog completely hidden (no console window)

Set objShell = CreateObject("WScript.Shell")
Set objFSO = CreateObject("Scripting.FileSystemObject")

strScriptDir = objFSO.GetParentFolderName(WScript.ScriptFullName)
strPythonW = "C:\Users\HP\AppData\Local\Python\pythoncore-3.13-64\pythonw.exe"
strLauncher = strScriptDir & "\kyara_launcher.py"

If Not objFSO.FileExists(strPythonW) Then
    strPythonW = "pythonw.exe"
End If

objShell.CurrentDirectory = strScriptDir
' 0 = Hide window, False = Do not wait for process to finish
objShell.Run """" & strPythonW & """ """ & strLauncher & """", 0, False
