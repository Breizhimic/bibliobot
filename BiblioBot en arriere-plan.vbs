' Lance BiblioBot sans fenetre. Utilise par le demarrage automatique de Windows
' (raccourci "BiblioBot" dans le dossier Demarrage), avec l'argument /demarrage
' qui laisse d'abord 30 s a Tailscale, au reseau et a Ollama pour demarrer.
'
' Arret : "Arreter BiblioBot.bat". Journal du serveur : logs\serveur.log
Option Explicit
Dim fso, shell, dossier, bat, journal, commande

Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
dossier = fso.GetParentFolderName(WScript.ScriptFullName)
bat = dossier & "\Lancer BiblioBot.bat"
journal = dossier & "\logs\serveur.log"

If Not fso.FolderExists(dossier & "\logs") Then fso.CreateFolder(dossier & "\logs")
If WScript.Arguments.Count > 0 Then
    If LCase(WScript.Arguments(0)) = "/demarrage" Then WScript.Sleep 30000
End If

' cmd /c ""...bat" /fond > "...log" 2>&1" : les guillemets exterieurs sont
' retires par cmd, ceux des chemins (qui contiennent des espaces) restent.
commande = "cmd /c """"" & bat & """ /fond > """ & journal & """ 2>&1"""
shell.CurrentDirectory = dossier
shell.Run commande, 0, False
