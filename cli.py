"""python cli.py run pipelines/storage_stop_request.json --input user_id=u1"""

import sys

from nodeflow.cli import main

if __name__ == "__main__":
    sys.exit(main())
