"""
Run a chain mimicker instance.
The config file path is read from MIMICKER_CONFIG (default: config.toml).
"""

import os

from src.chain_mimicker import ChainMimicker

if __name__ == '__main__':
    ChainMimicker(config_file=os.environ.get(
        'MIMICKER_CONFIG', 'config.toml')).run()
