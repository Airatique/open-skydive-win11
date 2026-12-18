"""Bundle the QML modules used by the overlays without the unrelated Qt web engine."""
from pathlib import Path

from PyInstaller.utils.hooks.qt import add_qt6_dependencies, pyside6_library_info

hiddenimports, binaries, datas = add_qt6_dependencies(__file__)
root = Path(pyside6_library_info.location["QmlImportsPath"])
for name in ("QtQml", "QtQml/Models", "QtQml/WorkerScript", "QtQuick", "QtQuick/Window", "QtQuick/Shapes"):
    destination = str(Path(pyside6_library_info.qt_rel_dir) / "qml" / name)
    datas.append((str(root / name / "qmldir"), destination))
    binaries.extend((str(file), destination) for file in (root / name).glob("*.dll"))
