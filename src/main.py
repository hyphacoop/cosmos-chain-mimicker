"""
Run a chain mimicker instance.
"""

from src.chain_mimicker import ChainMimicker

if __name__ == '__main__':
    ChainMimicker(config_file='config.toml').run()
