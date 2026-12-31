"""One real memory test per expected PCI address. Do not count duplicate rows."""
import json
from pathlib import Path
import sys


def verify(pci, rows):
    want = {address.lower() for address in pci}
    if not want or len(want) != len(pci) or len(rows) != len(want):
        raise ValueError('incomplete GPU memory test')
    for index,row in enumerate(rows):
        if (row['ok'] is not True or row['tested_mib'] < 256 or row['wrong_words'] != 0
                or row['device'] != index or row['pci'].lower() not in want):
            raise ValueError('wrong device or failed memory test')
        want.remove(row['pci'].lower())


if __name__ == '__main__':
    try:
        verify(sys.argv[1].split(','), [json.loads(row) for row in Path(sys.argv[2]).read_text().splitlines()])
    except (KeyError,TypeError,AttributeError,OSError,ValueError):
        sys.exit('GPU memory test incomplete or failed')
