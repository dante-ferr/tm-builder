"""Export a diagram using the same Graphviz build as the live viewer."""

from pathlib import Path
import re
import shutil
import subprocess

from tm_builder.definition import MachineDefinition
from tm_builder.designer import WEB, ensure_assets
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


def _slug(name: str) -> str:
    return re.sub(r'[^A-Za-z0-9_.-]+', '-', name).strip('-._').lower() or 'module'


def module_diagrams(definition: MachineDefinition) -> dict[str, str]:
    """DOT per file: an overview of how modules connect, then each module with its neighbours and legend."""
    modules = effective_modules(definition)
    files = {'00-overview': machine_diagram(definition, legend=True,
                                            collapsed=[m.name for m in modules]).source}
    for number, module in enumerate(modules, 1):
        files[f'{number:02d}-{_slug(module.name)}'] = machine_diagram(definition, legend=True, focus=module.name).source
    return files


def export_modules(definition: MachineDefinition, directory: Path, extension: str = 'svg') -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for name, dot in module_diagrams(definition).items():
        target = directory / f'{name}.{extension}'
        target.write_text(dot if extension == 'dot' else render_svg(dot))
        written.append(target)
    return written


def export_diagram(definition: MachineDefinition, target: Path, split: bool = False):
    if split:
        export_modules(definition, target)
        return target
    if target.suffix.lower() not in ('.svg', '.dot'):
        raise ValueError('Choose a .svg or .dot output file.')
    dot = machine_diagram(definition, legend=True).source
    rendered = dot if target.suffix.lower() == '.dot' else render_svg(dot)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(rendered)
    return target
