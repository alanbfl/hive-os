"""Rendered layout auditor for the Hive Global UI/UX package.

Usage:
    python ui_snapshot_auditor.py audit-json <layout_json_path> [--json]
    python ui_snapshot_auditor.py capture <url_or_html> --out-dir <dir> [--json]

Layout report JSON schema (every key optional except where noted):
    {
      "target": str,              label used as PATH in diagnostics
      "viewport": {"name": "desktop"|"tablet"|"mobile", "width": int,
                   "height": int, "color_scheme": "light"|"dark"},
      "device": "desktop"|"tablet"|"mobile",   overrides viewport.name
      "scroll_width": int,        document.documentElement.scrollWidth
      "client_width": int,        document.documentElement.clientWidth
      "boxes": [{"id": str, "x": num, "y": num, "width": num, "height": num}],
                                  sibling boxes that must not overlap
      "touch_targets": [{"id", "x", "y", "width", "height"}],
                                  interactive boxes, >= 44x44 on mobile and tablet
      "contrast_pairs": [{"id": str, "fg": [r, g, b], "bg": [r, g, b]}]
                                  channels 0..255, WCAG 2.1 AA minimum 4.5:1
    }

audit_layout_report() returns {'diagnostics': [POSIX lines], 'score': float,
'verdict': 'PASS'|'FAIL'}. The score is the fraction of the four checks
(overflow, collisions, touch targets, contrast) that pass. Diagnostics use
PATH:LINE:COL: [SEVERITY] MSG with line and column 1.

capture renders the target in all six VIEWPORT_MATRIX combinations with
Playwright, saves one screenshot per combination into --out-dir, gathers DOM
geometry and computed colors, and audits each combination. Without Playwright
it prints a [WARN] diagnostic and exits 0.

Exit codes: 0 PASS, 1 FAIL, 2 usage error.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

MIN_CONTRAST = 4.5
MIN_TOUCH_PX = 44
TOUCH_DEVICES = ('mobile', 'tablet')
VIEWPORT_SIZES = (('desktop', 1440, 900), ('tablet', 768, 1024), ('mobile', 390, 844))
VIEWPORT_MATRIX = tuple({'name': name, 'width': width, 'height': height, 'color_scheme': scheme}
                        for name, width, height in VIEWPORT_SIZES for scheme in ('light', 'dark'))
DOM_PROBE = """() => {
  const doc = document.documentElement;
  const parse = (value) => (value.match(/[\\d.]+/g) || []).slice(0, 4).map(Number);
  const background = (node) => {
    for (let el = node; el; el = el.parentElement) {
      const rgba = parse(getComputedStyle(el).backgroundColor);
      if (rgba.length >= 3 && (rgba.length < 4 || rgba[3] > 0)) { return rgba.slice(0, 3); }
    }
    return matchMedia('(prefers-color-scheme: dark)').matches ? [0, 0, 0] : [255, 255, 255];
  };
  const selector = 'a, button, input, select, textarea, [role="button"], [tabindex]';
  const nodes = Array.from(document.querySelectorAll(selector)).slice(0, 200);
  const label = (el) => el.id || (el.tagName.toLowerCase() + '#' + nodes.indexOf(el));
  const rects = nodes.map((el) => {
    const r = el.getBoundingClientRect();
    return {id: label(el), x: r.x, y: r.y, width: r.width, height: r.height};
  }).filter((box) => box.width > 0 && box.height > 0);
  const pairs = nodes.filter((el) => el.textContent.trim()).map((el) => ({
    id: label(el), fg: parse(getComputedStyle(el).color).slice(0, 3), bg: background(el)}));
  return {scroll_width: doc.scrollWidth, client_width: doc.clientWidth,
          boxes: rects, touch_targets: rects, contrast_pairs: pairs};
}"""


def linearize(channel: float) -> float:
    """Linearizes one sRGB channel in 0..1 per WCAG 2.1."""
    if channel <= 0.03928:
        return channel / 12.92
    return ((channel + 0.055) / 1.055) ** 2.4


def relative_luminance(r: float, g: float, b: float) -> float:
    """Returns the WCAG 2.1 relative luminance of an sRGB color with 0..255 channels."""
    red, green, blue = (linearize(value / 255.0) for value in (r, g, b))
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast_ratio(fg_rgb: Sequence[float], bg_rgb: Sequence[float]) -> float:
    """Returns the WCAG 2.1 contrast ratio between two [r, g, b] colors."""
    first = relative_luminance(*fg_rgb[:3])
    second = relative_luminance(*bg_rgb[:3])
    lighter, darker = max(first, second), min(first, second)
    return (lighter + 0.05) / (darker + 0.05)


def audit_contrast_pairs(pairs: Sequence[dict], min_ratio: float = MIN_CONTRAST) -> List[dict]:
    """Returns {'id', 'ratio', 'min_ratio'} for every pair below the minimum ratio."""
    failures = []
    for pair in pairs:
        ratio = contrast_ratio(pair['fg'], pair['bg'])
        if ratio < min_ratio:
            failures.append({'id': pair.get('id', '?'), 'ratio': round(ratio, 2), 'min_ratio': min_ratio})
    return failures


def boxes_overlap(first: dict, second: dict) -> bool:
    """Tells whether two boxes share interior area; touching edges do not count."""
    return (first['x'] < second['x'] + second['width'] and second['x'] < first['x'] + first['width']
            and first['y'] < second['y'] + second['height'] and second['y'] < first['y'] + first['height'])


def check_bounding_box_collisions(boxes: Sequence[dict]) -> List[Tuple[str, str]]:
    """Returns the (id, id) pairs of boxes whose areas overlap."""
    return [(first['id'], second['id'])
            for index, first in enumerate(boxes) for second in boxes[index + 1:]
            if boxes_overlap(first, second)]


def check_horizontal_overflow(scroll_width: float, client_width: float) -> bool:
    """Returns True when the document scrolls horizontally."""
    return scroll_width > client_width


def undersized_touch_targets(targets: Sequence[dict], minimum: int = MIN_TOUCH_PX) -> List[dict]:
    """Returns the touch target boxes smaller than minimum x minimum pixels."""
    return [box for box in targets if box['width'] < minimum or box['height'] < minimum]


def report_device(report: dict) -> str:
    """Returns the device class named by the report, lowercased."""
    viewport = report.get('viewport') or {}
    return str(report.get('device') or viewport.get('name') or '').lower()


def overflow_diagnostics(target: str, report: dict) -> List[str]:
    """Returns the overflow diagnostic when the report shows horizontal scrolling."""
    if 'scroll_width' not in report or 'client_width' not in report:
        return []
    if not check_horizontal_overflow(report['scroll_width'], report['client_width']):
        return []
    return ['%s:1:1: [FAIL] horizontal_overflow: scroll_width %s > client_width %s'
            % (target, report['scroll_width'], report['client_width'])]


def collision_diagnostics(target: str, report: dict) -> List[str]:
    """Returns one diagnostic per colliding sibling box pair."""
    return ['%s:1:1: [FAIL] box_collision: %s overlaps %s' % (target, first, second)
            for first, second in check_bounding_box_collisions(report.get('boxes') or [])]


def touch_diagnostics(target: str, report: dict) -> List[str]:
    """Returns one diagnostic per undersized touch target on mobile and tablet."""
    device = report_device(report)
    if device not in TOUCH_DEVICES:
        return []
    return ['%s:1:1: [FAIL] touch_target: %s is %sx%s on %s, minimum %dx%d'
            % (target, box.get('id', '?'), box['width'], box['height'], device, MIN_TOUCH_PX, MIN_TOUCH_PX)
            for box in undersized_touch_targets(report.get('touch_targets') or [])]


def contrast_diagnostics(target: str, report: dict) -> List[str]:
    """Returns one diagnostic per contrast pair below WCAG 2.1 AA."""
    return ['%s:1:1: [FAIL] contrast: %s ratio %.2f below %.1f'
            % (target, item['id'], item['ratio'], item['min_ratio'])
            for item in audit_contrast_pairs(report.get('contrast_pairs') or [])]


def audit_layout_report(report_dict: dict) -> dict:
    """Runs all four layout checks and returns diagnostics, score and verdict."""
    target = str(report_dict.get('target') or 'layout')
    groups = [check(target, report_dict) for check in
              (overflow_diagnostics, collision_diagnostics, touch_diagnostics, contrast_diagnostics)]
    diagnostics = [line for group in groups for line in group]
    passed = sum(1 for group in groups if not group)
    return {'diagnostics': diagnostics, 'score': round(passed / len(groups), 4),
            'verdict': 'PASS' if not diagnostics else 'FAIL'}


def emit(result: dict, as_json: bool) -> int:
    """Prints an audit result and returns its exit code."""
    if as_json:
        print(json.dumps(result, indent=2))
    else:
        for line in result['diagnostics']:
            print(line)
        print('ui_snapshot_auditor:1:1: [INFO] score %.4f verdict %s' % (result['score'], result['verdict']))
    return 0 if result['verdict'] == 'PASS' else 1


def usage_error(target: str, message: str) -> int:
    """Prints a POSIX usage diagnostic on stderr and returns exit code 2."""
    print('%s:1:1: [ERROR] %s' % (target, message), file=sys.stderr)
    return 2


def run_audit_json(layout_path: str, as_json: bool) -> int:
    """Loads a layout report from disk, audits it and prints the result."""
    path = Path(layout_path)
    if not path.is_file():
        return usage_error(layout_path, 'layout report does not exist')
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            report = json.load(handle)
    except (OSError, ValueError) as exc:
        return usage_error(layout_path, 'unreadable layout report: %s' % exc)
    if not isinstance(report, dict):
        return usage_error(layout_path, 'layout report must be a JSON object')
    report.setdefault('target', layout_path)
    return emit(audit_layout_report(report), as_json)


def target_url(target: str) -> Optional[str]:
    """Returns a navigable URL for a target, or None when it is inline HTML."""
    if target.lstrip().startswith('<'):
        return None
    if '://' in target:
        return target
    return Path(target).resolve().as_uri()


def capture_combo(browser: object, target: str, combo: dict, out_dir: Path) -> dict:
    """Renders one viewport combination, saves its screenshot and audits its geometry."""
    context = browser.new_context(viewport={'width': combo['width'], 'height': combo['height']},
                                  color_scheme=combo['color_scheme'])
    page = context.new_page()
    url = target_url(target)
    if url is None:
        page.set_content(target)
    else:
        page.goto(url)
    label = '%s-%s' % (combo['name'], combo['color_scheme'])
    page.screenshot(path=str(out_dir / ('%s.png' % label)), full_page=True)
    report = page.evaluate(DOM_PROBE)
    context.close()
    report.update({'viewport': combo, 'target': '%s[%s]' % (target if url else 'inline-html', label)})
    return audit_layout_report(report)


def combine_runs(runs: List[dict]) -> dict:
    """Merges per-combination audits into one scored result."""
    return {'diagnostics': [line for run in runs for line in run['diagnostics']],
            'score': round(sum(run['score'] for run in runs) / len(runs), 4),
            'verdict': 'PASS' if all(run['verdict'] == 'PASS' for run in runs) else 'FAIL',
            'runs': runs}


def run_capture(target: str, out_dir: str, as_json: bool) -> int:
    """Captures and audits the target across VIEWPORT_MATRIX with Playwright."""
    try:
        from playwright.sync_api import Error as PlaywrightError, sync_playwright
    except ImportError:
        print('%s:1:1: [WARN] playwright not installed; capture skipped' % target)
        return 0
    folder = Path(out_dir)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        with sync_playwright() as driver:
            browser = driver.chromium.launch()
            runs = [capture_combo(browser, target, combo, folder) for combo in VIEWPORT_MATRIX]
            browser.close()
    except PlaywrightError as exc:
        print('%s:1:1: [ERROR] capture failed: %s' % (target, str(exc).splitlines()[0]))
        return 1
    return emit(combine_runs(runs), as_json)


def build_parser() -> argparse.ArgumentParser:
    """Builds the command line parser with the audit-json and capture subcommands."""
    parser = argparse.ArgumentParser(description='Rendered layout auditor across the viewport matrix.')
    commands = parser.add_subparsers(dest='command')
    audit = commands.add_parser('audit-json', help='audit a layout report JSON file')
    audit.add_argument('layout_json_path')
    audit.add_argument('--json', action='store_true', help='print the JSON result')
    capture = commands.add_parser('capture', help='render and audit a URL or HTML target')
    capture.add_argument('target', metavar='url_or_html')
    capture.add_argument('--out-dir', required=True, help='screenshot output directory')
    capture.add_argument('--json', action='store_true', help='print the JSON result')
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Parses arguments, dispatches the subcommand and returns the exit code."""
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)
    if args.command == 'audit-json':
        return run_audit_json(args.layout_json_path, args.json)
    if args.command == 'capture':
        return run_capture(args.target, args.out_dir, args.json)
    return usage_error('ui_snapshot_auditor', 'subcommand required: audit-json or capture')


if __name__ == '__main__':
    sys.exit(main())
