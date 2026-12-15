import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[4]))
from backend.skill_runtime.traffic_cli import main
if __name__ == '__main__': main('traffic-turn-ratio-generation-skill')
