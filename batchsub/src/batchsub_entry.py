"""PyInstaller 可执行入口。"""

import multiprocessing

from batchsub.cli import main


if __name__ == "__main__":
    multiprocessing.freeze_support()
    multiprocessing.set_start_method("spawn", force=True)
    main()

