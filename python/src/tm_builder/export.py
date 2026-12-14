"""Export a diagram using the same Graphviz build as the live viewer."""

from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from tm_builder.definition import MachineDefinition
from tm_builder.designer import WEB, WEB_PROJECT, ensure_assets
from tm_builder.diagram import machine_diagram
from tm_builder.modules import effective_modules


def render_svg(dot: str) -> str:
    ensure_assets()
    node = shutil.which('node')
    if not node:
        raise RuntimeError('Install Node.js to export SVG diagrams.')
    result = subprocess.run([node, str(WEB / 'assets/render.cjs')], input=dot,
                            text=True, capture_output=True, timeout=120)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or 'Graphviz rendering failed')
    return result.stdout


WEB_SHARP = WEB_PROJECT / 'node_modules/sharp'
MIN_DPI, MAX_DPI, DEFAULT_DPI = 72, 1200, 300
MAX_PIXELS = 32000  # longest side; larger images exhaust memory in every rasterizer
SHARP_SCRIPT = """
const [module, svg, out, width, background] = process.argv.slice(1);
const sharp = require(module);
// sharp's SVG density handling over-scales pt units, so rasterize at 72 and resize.
sharp(svg, {density: 72}).resize({width: Number(width)})
  .flatten(background === 'none' ? false : {background})
  .png({compressionLevel: 9}).toFile(out).catch(e => { console.error(e.message); process.exit(1); });
"""


def _svg_size(svg: str) -> tuple[float, float]:
    """Natural width and height of the SVG in points (Graphviz writes pt units)."""
    match = re.search(r'<svg[^>]*?\bwidth="([\d.]+)pt"[^>]*?\bheight="([\d.]+)pt"', svg)
    if not match:
        raise RuntimeError('Could not read the diagram size from the SVG.')
    return float(match[1]), float(match[2])


def render_png(svg: str, dpi: int = DEFAULT_DPI, transparent: bool = False) -> bytes:
    """Rasterize a diagram SVG. 72 DPI is one pixel per point; 300 is print quality.

    Uses ``rsvg-convert``, then Inkscape, then ``sharp`` from the web project's
    dependencies, whichever is installed first. Text is anti-aliased and the
    background is white unless ``transparent``.
    """
    if type(dpi) is not int or not MIN_DPI <= dpi <= MAX_DPI:
        raise ValueError(f'Resolution must be an integer between {MIN_DPI} and {MAX_DPI} DPI.')
    width, height = _svg_size(svg)
    longest = max(width, height) * dpi / 72
    if longest > MAX_PIXELS:
        limit = int(MAX_PIXELS * 72 / max(width, height))
        raise ValueError(f'At {dpi} DPI this diagram would be {longest:.0f} px wide or tall '
                         f'(limit {MAX_PIXELS}). Use --dpi {max(limit, MIN_DPI)} or lower, '
                         'or export modules separately with --split.')
    background = 'none' if transparent else '#ffffff'
    with tempfile.TemporaryDirectory(prefix='tm-builder-png-') as directory:
        source, target = Path(directory) / 'diagram.svg', Path(directory) / 'diagram.png'
        source.write_text(svg, encoding='utf-8')
        rsvg, inkscape, node = shutil.which('rsvg-convert'), shutil.which('inkscape'), shutil.which('node')
        sharp = WEB_SHARP if node and WEB_SHARP.is_dir() else None
        if rsvg:
            command = [rsvg, '--dpi-x', str(dpi), '--dpi-y', str(dpi), '--background-color', background,
                       '--output', str(target), str(source)]
        elif inkscape:
            command = [inkscape, str(source), '--export-type=png', f'--export-dpi={dpi * 96 // 72}',
                       f'--export-background-opacity={0 if transparent else 1}',
                       *([] if transparent else ['--export-background=white']),
                       f'--export-filename={target}']
        elif sharp:
            command = [node, '-e', SHARP_SCRIPT, str(sharp), str(source), str(target), str(round(width * dpi / 72)), background]
        else:
            raise RuntimeError('Install librsvg (rsvg-convert) or Inkscape to export PNG diagrams.')
        result = subprocess.run(command, capture_output=True, text=True, timeout=300)
        if result.returncode or not target.is_file():
            raise RuntimeError(result.stderr.strip() or 'PNG rendering failed')
        return target.read_bytes()


def _slug(name: str) -> str:
    # Keep names readable (accents, spaces); drop only characters unsafe in file names.
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]+', '-', name).strip(' .-') or 'module'


def module_diagram(definition: MachineDefinition, module: str | None = None) -> str:
    """DOT for one module and its neighbours, or the overview of all modules when ``module`` is None."""
    if module is None:
        return machine_diagram(definition,
                               collapsed=[m.name for m in effective_modules(definition)]).source
    return machine_diagram(definition, focus=module).source


def module_diagrams(definition: MachineDefinition) -> dict[str, str]:
    """DOT per file: an overview of how modules connect, then each module."""
    files = {'00-Overview': module_diagram(definition)}
    for number, module in enumerate(effective_modules(definition), 1):
        files[f'{number:02d}-{_slug(module.name)}'] = module_diagram(definition, module.name)
    return files


def _write(target: Path, dot: str, dpi: int, transparent: bool) -> None:
    extension = target.suffix.lower()
    if extension == '.dot':
        target.write_text(dot)
    elif extension == '.png':
        target.write_bytes(render_png(render_svg(dot), dpi, transparent))
    else:
        target.write_text(render_svg(dot))


def export_modules(definition: MachineDefinition, directory: Path, extension: str = 'svg',
                   dpi: int = DEFAULT_DPI, transparent: bool = False) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for name, dot in module_diagrams(definition).items():
        target = directory / f'{name}.{extension}'
        _write(target, dot, dpi, transparent)
        written.append(target)
    return written


def export_diagram(definition: MachineDefinition, target: Path, split: bool = False,
                   format: str | None = None, dpi: int = DEFAULT_DPI, transparent: bool = False):
    """Write the diagram as SVG, DOT, or PNG; ``format`` only matters with ``split``."""
    if split:
        export_modules(definition, target, format or 'svg', dpi, transparent)
        return target
    if target.suffix.lower() not in ('.svg', '.dot', '.png'):
        raise ValueError('Choose a .svg, .png, or .dot output file.')
    dot = machine_diagram(definition).source
    target.parent.mkdir(parents=True, exist_ok=True)
    _write(target, dot, dpi, transparent)
    return target
