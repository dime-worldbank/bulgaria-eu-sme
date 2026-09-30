# Start the pipeline when the user runs: python3 -m eumis
from .pipeline import main

# Return the pipeline result to the terminal: zero for success, one for failure.
raise SystemExit(main())
