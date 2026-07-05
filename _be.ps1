$env:TRAVEL_PLANNER_HOST='0.0.0.0'
Set-Location 'C:\code\travel-planner'
& 'C:\ProgramData\anaconda3\Scripts\conda.exe' run -n travel-planner travel-planner serve *> 'C:\code\travel-planner\backend.log' 2>&1
