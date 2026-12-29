@echo off
rem Run by schedules set up with version 0.2 or older; new ones use run-collector.pyw
cd /d "%~dp0.."
if not exist logs mkdir logs
".venv\Scripts\python.exe" -m collector run >nul 2>> logs\collector.err.log
