"""Package table exports produced by the Python exporter for browser downloads."""

import io
from pathlib import Path
import re
import tempfile
import zipfile

from tm_builder.definition import MachineDefinition
from tm_builder.table import export_table


def export_modules_zip(definition: MachineDefinition, filename: str):
    from tm_builder.export import export_modules
    default = re.sub(r'[^A-Za-z0-9_.-]+', '-', Path(filename).stem).strip('._-') or 'machine'
    with tempfile.TemporaryDirectory(prefix='tm-builder-download-') as directory:
        files = export_modules(definition, Path(directory) / default)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for path in files:
                archive.write(path, f'{default}/{path.name}')
        return buffer.getvalue(), 'application/zip', f'{default}-modules.zip'


def export_module_svg(definition: MachineDefinition, filename: str, module):
    from tm_builder.export import module_diagram, render_svg
    if module is not None and not isinstance(module, str):
        raise ValueError('Choose a module to export.')
    name = re.sub(r'[^A-Za-z0-9_.-]+', '-', f'{Path(filename).stem}-{module or "overview"}').strip('._-')
    return (render_svg(module_diagram(definition, module)).encode(),
            'image/svg+xml; charset=utf-8', f'{name or "module"}.svg')


def export_download(definition: MachineDefinition, filename: str, options: dict):
    format = options.get('format', 'image')
    if format == 'svg-modules':
        return export_modules_zip(definition, filename)
    if format == 'svg-module':
        return export_module_svg(definition, filename, options.get('module'))
    style = options.get('style', 'readable')
    language = options.get('language', 'english')
    layout = options.get('layout', 'split')
    dpi = options.get('dpi', 200)
    if (format not in ('csv', 'image', 'tex') or style not in ('readable', 'formal')
            or language not in ('english', 'portuguese') or layout not in ('split', 'long')):
        raise ValueError('Choose a supported format, style, language, and layout.')
    if type(dpi) is not int or not 72 <= dpi <= 600:
        raise ValueError('Resolution must be an integer between 72 and 600 DPI.')
    default = re.sub(r'[^A-Za-z0-9_.-]+', '-', Path(filename).stem).strip('._-') or 'machine'
    name = options.get('name') or f'{default[:80]}-{style}'
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,99}', name):
        raise ValueError('File name must be 1–100 letters, numbers, dots, underscores, or hyphens; start with a letter or number.')
    extension = 'png' if format == 'image' else format
    with tempfile.TemporaryDirectory(prefix='tm-builder-download-') as directory:
        work = Path(directory)
        output = work / f'{name}.{extension}'
        produced = export_table(definition, output, format=format, style=style,
                                layout=layout, dpi=dpi, language=language)
        files = []
        for path in produced:
            resolved = path.resolve()
            if resolved.parent != work.resolve() or not resolved.is_file():
                raise RuntimeError('The exporter did not produce a download.')
            files.append(resolved)
        if format == 'image' and layout == 'split':
            files.sort(key=lambda path: int(path.stem.rsplit('-', 1)[1]))
        if not files:
            raise RuntimeError('The exporter did not produce a download.')
        if len(files) == 1:
            mime = {'csv': 'text/csv; charset=utf-8', 'image': 'image/png',
                    'tex': 'application/x-tex; charset=utf-8'}[format]
            return files[0].read_bytes(), mime, files[0].name
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for path in files:
                archive.write(path, path.name)
        return buffer.getvalue(), 'application/zip', f'{name}.zip'
