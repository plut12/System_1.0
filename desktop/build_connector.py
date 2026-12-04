"""Build the self-contained, dependency-free download from the desktop sources."""
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


def build():
    here = Path(__file__).resolve().parent
    dest = here.parent / 'frontend' / 'public' / 'downloads' / 'haigong-directory-connector.pyz'
    dest.parent.mkdir(parents=True, exist_ok=True)
    sources = {name: (here / name).read_bytes() for name in ('workspace_connector.py','directory_files.py','connector_gui.py')}
    sources['__main__.py'] = b'from workspace_connector import main\nraise SystemExit(main())\n'
    with ZipFile(dest, 'w') as archive:
        for name, content in sources.items():
            archive.writestr(ZipInfo(name, (2020,1,1,0,0,0)), content, compress_type=ZIP_DEFLATED)
    return dest


if __name__ == '__main__':
    print(build())
