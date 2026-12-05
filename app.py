"""Start the Student Secretary UI: python -m streamlit run app.py

The UI itself lives in secretary/ui/app.py (Layer 5). This launcher keeps the
run command short and puts the repository root on the import path.
"""

import runpy
from pathlib import Path

runpy.run_path(str(Path(__file__).parent / "secretary" / "ui" / "app.py"), run_name="__main__")
