from pathlib import Path
from experiments.common.runner import main

if __name__ == '__main__':
    main(Path(__file__).resolve().parent, 'evaluate')
