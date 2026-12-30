' Starts Shorts Maker quietly in the background (log goes to log.txt)
Set shell = CreateObject("WScript.Shell")
folder = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = folder
shell.Run "cmd /c .venv\Scripts\python.exe -u -m uvicorn app:app --port 8001 >> log.txt 2>&1", 0, False
