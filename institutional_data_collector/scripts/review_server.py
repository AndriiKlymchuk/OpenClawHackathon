#!/usr/bin/env python3
"""
Data Review Server for OpenClaw institutional memory pipeline.

Shows scraped data vs filtered data side-by-side with full diff.

Usage:
    python institutional_data_collector/scripts/review_server.py
    python institutional_data_collector/scripts/review_server.py --port 9000

Then open http://localhost:8080
"""

import argparse
import json
import sys
import time
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from collector_common import DATA_DIR as DEFAULT_DATA_DIR


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = DEFAULT_DATA_DIR
SCRAPED_DIR = DATA_DIR / "01_scraped"
FILTERED_DIR = DATA_DIR / "02_filtered"
PREPARED_DIR = DATA_DIR / "03_prepared_embeddings"
HTML_PATH = BASE_DIR / "review.html"

# Global state (populated by background thread)
_index = {}        # (type, number) -> info dict with _-prefixed file offsets
_items_list = []   # sorted list for pagination (public fields only, no offsets)
_stats = {}
_ready = threading.Event()
_status_message = "Starting..."


# ---------------------------------------------------------------------------
# Index build
# ---------------------------------------------------------------------------

def _read_jsonl_with_offsets(filepath, type_override=None):
    """Read JSONL and return {(type, number): {offset, length, summary…}}."""
    result = {}
    if not filepath.exists():
        return result

    with filepath.open("rb") as f:
        while True:
            offset = f.tell()
            raw = f.readline()
            if not raw:
                break
            raw_stripped = raw.strip()
            if not raw_stripped:
                continue
            try:
                obj = json.loads(raw_stripped)
                number = obj['number']
                type_name = type_override or obj.get('type', 'issue')
                key = (type_name, number)
                result[key] = {
                    'offset': offset,
                    'length': len(raw_stripped),
                    'title': obj.get('title') or '',
                    'author': obj.get('author') or '',
                    'created_at': obj.get('created_at') or '',
                    'closed_at': obj.get('closed_at') or '',
                    'labels': obj.get('labels') or [],
                    'html_url': obj.get('html_url') or '',
                    'state': obj.get('state') or '',
                    'merged': bool(obj.get('merged', False)),
                    'state_reason': obj.get('state_reason'),
                    'comment_count': obj.get('comment_count', 0),
                    'comments_in_file': len(obj.get('comments') or []),
                    'reviews_in_file': len(obj.get('reviews') or []),
                }
            except (json.JSONDecodeError, KeyError, TypeError):
                pass
    return result


def _build_index():
    global _index, _items_list, _stats, _status_message

    try:
        t0 = time.time()

        _status_message = "Reading scraped/issues.jsonl…"
        scraped_issues = _read_jsonl_with_offsets(SCRAPED_DIR / 'issues.jsonl', 'issue')

        _status_message = "Reading scraped/prs.jsonl…"
        scraped_prs = _read_jsonl_with_offsets(SCRAPED_DIR / 'prs.jsonl', 'pr')

        _status_message = "Reading filtered/issues.jsonl…"
        filt_issues = _read_jsonl_with_offsets(FILTERED_DIR / 'issues.jsonl', 'issue')

        _status_message = "Reading filtered/issues_no_discussion.jsonl…"
        filt_issues_nd = _read_jsonl_with_offsets(FILTERED_DIR / 'issues_no_discussion.jsonl', 'issue')

        _status_message = "Reading filtered/prs.jsonl…"
        filt_prs = _read_jsonl_with_offsets(FILTERED_DIR / 'prs.jsonl', 'pr')

        _status_message = "Reading filtered/prs_no_discussion.jsonl…"
        filt_prs_nd = _read_jsonl_with_offsets(FILTERED_DIR / 'prs_no_discussion.jsonl', 'pr')

        _status_message = "Reading prepared/issues.jsonl…"
        prepared_issues = _read_jsonl_with_offsets(PREPARED_DIR / 'issues.jsonl', 'issue')

        _status_message = "Reading prepared/prs.jsonl…"
        prepared_prs = _read_jsonl_with_offsets(PREPARED_DIR / 'prs.jsonl', 'pr')

        _status_message = "Building unified index…"

        all_scraped = {}
        all_scraped.update(scraped_issues)
        all_scraped.update(scraped_prs)
        all_prepared = {}
        all_prepared.update(prepared_issues)
        all_prepared.update(prepared_prs)

        new_index = {}

        for key, s in all_scraped.items():
            type_name, number = key

            # Locate this item in filtered output
            if key in filt_issues:
                f = filt_issues[key]
                f_file = 'issues.jsonl'
                f_bucket = 'with_discussion'
            elif key in filt_issues_nd:
                f = filt_issues_nd[key]
                f_file = 'issues_no_discussion.jsonl'
                f_bucket = 'no_discussion'
            elif key in filt_prs:
                f = filt_prs[key]
                f_file = 'prs.jsonl'
                f_bucket = 'with_discussion'
            elif key in filt_prs_nd:
                f = filt_prs_nd[key]
                f_file = 'prs_no_discussion.jsonl'
                f_bucket = 'no_discussion'
            else:
                f = None
                f_file = None
                f_bucket = None

            # Determine filter status
            if f is None:
                status = 'rejected'
                stripped_count = 0
            else:
                orig_total = s['comments_in_file'] + s['reviews_in_file']
                filt_total = f['comments_in_file'] + f['reviews_in_file']
                stripped_count = max(0, orig_total - filt_total)
                if f_bucket == 'no_discussion':
                    status = 'no_discussion'
                else:
                    status = 'stripped' if stripped_count > 0 else 'preserved'

            scraped_file = 'issues.jsonl' if type_name == 'issue' else 'prs.jsonl'
            prepared_file = None
            prepared = all_prepared.get(key)
            if prepared:
                prepared_file = 'issues.jsonl' if type_name == 'issue' else 'prs.jsonl'

            new_index[key] = {
                # Public display fields
                'number': number,
                'type': type_name,
                'title': s['title'],
                'author': s['author'],
                'created_at': s['created_at'],
                'closed_at': s['closed_at'],
                'labels': s['labels'],
                'html_url': s['html_url'],
                'state': s['state'],
                'merged': s['merged'],
                'state_reason': s['state_reason'],
                'status': status,
                'original_comments': s['comments_in_file'],
                'original_reviews': s['reviews_in_file'],
                'filtered_comments': f['comments_in_file'] if f else 0,
                'filtered_reviews': f['reviews_in_file'] if f else 0,
                'stripped_count': stripped_count,
                'prepared': bool(prepared),
                # Internal file location (prefixed with _)
                '_scraped_file': scraped_file,
                '_scraped_offset': s['offset'],
                '_scraped_length': s['length'],
                '_filtered_file': f_file,
                '_filtered_offset': f['offset'] if f else None,
                '_filtered_length': f['length'] if f else None,
                '_prepared_file': prepared_file,
                '_prepared_offset': prepared['offset'] if prepared else None,
                '_prepared_length': prepared['length'] if prepared else None,
            }

        _index = new_index
        _items_list = sorted(new_index.values(), key=lambda x: x['number'], reverse=True)

        counts = {}
        for v in new_index.values():
            counts[v['status']] = counts.get(v['status'], 0) + 1

        _stats = {
            'total': len(new_index),
            'by_status': {
                'rejected': counts.get('rejected', 0),
                'stripped': counts.get('stripped', 0),
                'preserved': counts.get('preserved', 0),
                'no_discussion': counts.get('no_discussion', 0),
            },
            'by_type': {
                'issue': sum(1 for v in new_index.values() if v['type'] == 'issue'),
                'pr': sum(1 for v in new_index.values() if v['type'] == 'pr'),
            },
            'prepared_total': sum(1 for v in new_index.values() if v['prepared']),
        }

        elapsed = time.time() - t0
        _status_message = f"Ready — {len(new_index):,} items indexed in {elapsed:.0f}s"
        _ready.set()

        print(f"\nIndex ready in {elapsed:.1f}s: {len(new_index):,} items total")
        for k, v in _stats['by_status'].items():
            print(f"  {k}: {v:,}")

    except Exception as e:
        import traceback
        _status_message = f"Error building index: {e}"
        print(f"ERROR: {e}", file=sys.stderr)
        traceback.print_exc()


# ---------------------------------------------------------------------------
# Detail loading (single-item seek)
# ---------------------------------------------------------------------------

def _read_item(filepath, offset, length):
    """Read and parse one JSON record from a JSONL file by byte offset."""
    with filepath.open("rb") as f:
        f.seek(offset)
        raw = f.read(length + 1024)  # small read buffer
        nl = raw.find(b'\n')
        if nl >= 0:
            raw = raw[:nl]
        return json.loads(raw.strip())


def _get_detail(type_name, number):
    key = (type_name, number)
    if key not in _index:
        return None

    info = _index[key]

    # Read scraped item
    scraped_path = SCRAPED_DIR / info['_scraped_file']
    scraped = _read_item(scraped_path, info['_scraped_offset'], info['_scraped_length'])

    # Read filtered item (may be None for rejected)
    filtered = None
    if info['_filtered_file']:
        filtered_path = FILTERED_DIR / info['_filtered_file']
        filtered = _read_item(filtered_path, info['_filtered_offset'], info['_filtered_length'])

    prepared = None
    if info['_prepared_file']:
        prepared_path = PREPARED_DIR / info['_prepared_file']
        prepared = _read_item(prepared_path, info['_prepared_offset'], info['_prepared_length'])

    # Diff comments by ID
    orig_comments = scraped.get('comments') or []
    filt_comment_ids = {c['id'] for c in ((filtered.get('comments') if filtered else None) or [])}
    comment_diff = [{**c, 'kept': c['id'] in filt_comment_ids} for c in orig_comments]

    # Diff reviews by (author, submitted_at) composite key (no stable ID)
    orig_reviews = scraped.get('reviews') or []
    filt_review_keys = {
        (r.get('author'), r.get('submitted_at'))
        for r in ((filtered.get('reviews') if filtered else None) or [])
    }
    review_diff = [
        {**r, 'kept': (r.get('author'), r.get('submitted_at')) in filt_review_keys}
        for r in orig_reviews
    ]

    # Public info (strip internal _ fields)
    public_info = {k: v for k, v in info.items() if not k.startswith('_')}

    return {
        'info': public_info,
        'scraped': scraped,
        'filtered': filtered,
        'prepared': prepared,
        'comment_diff': comment_diff,
        'review_diff': review_diff,
    }


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------

_LIST_FIELDS = [
    'number', 'type', 'title', 'author', 'created_at', 'closed_at',
    'labels', 'html_url', 'state', 'merged', 'state_reason', 'status',
    'original_comments', 'original_reviews', 'filtered_comments',
    'filtered_reviews', 'stripped_count',
    'prepared',
]


class ReviewHandler(BaseHTTPRequestHandler):

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        params = parse_qs(parsed.query)

        try:
            if path in ('/', '/index.html'):
                self._serve_file(HTML_PATH, 'text/html; charset=utf-8')
            elif path == '/api/status':
                self._json({'ready': _ready.is_set(), 'message': _status_message})
            elif path == '/api/stats':
                self._json({**_stats, 'ready': _ready.is_set()})
            elif path == '/api/items':
                self._handle_items(params)
            elif path.startswith('/api/item/'):
                parts = path.rstrip('/').split('/')
                # /api/item/{type}/{number}
                if len(parts) == 5:
                    _, _, _, type_name, num_str = parts
                    self._handle_detail(type_name, int(num_str))
                else:
                    self.send_error(400, 'Bad path')
            else:
                self.send_error(404)
        except Exception as e:
            import traceback
            traceback.print_exc()
            try:
                self.send_error(500, str(e))
            except Exception:
                pass

    def _handle_items(self, params):
        if not _ready.is_set():
            self._json({'error': 'Index not ready', 'ready': False, 'message': _status_message})
            return

        status_filter = params.get('filter', ['all'])[0]
        type_filter = params.get('type', ['all'])[0]
        search = params.get('search', [''])[0].lower().strip()
        sort = params.get('sort', ['number_desc'])[0]
        page = max(1, int(params.get('page', [1])[0]))
        per_page = min(200, max(10, int(params.get('per_page', [50])[0])))

        items = _items_list

        if status_filter != 'all':
            items = [x for x in items if x['status'] == status_filter]
        if type_filter != 'all':
            items = [x for x in items if x['type'] == type_filter]
        if search:
            items = [x for x in items
                     if search in x['title'].lower()
                     or search in str(x['number'])
                     or search in (x.get('author') or '').lower()]

        if sort == 'number_asc':
            items = sorted(items, key=lambda x: x['number'])
        elif sort == 'stripped_desc':
            items = sorted(items, key=lambda x: x['stripped_count'], reverse=True)
        # default: number_desc (already sorted)

        total = len(items)
        start = (page - 1) * per_page
        page_items = items[start:start + per_page]

        self._json({
            'total': total,
            'page': page,
            'per_page': per_page,
            'pages': max(1, (total + per_page - 1) // per_page),
            'items': [{k: item[k] for k in _LIST_FIELDS if k in item} for item in page_items],
        })

    def _handle_detail(self, type_name, number):
        if not _ready.is_set():
            self._json({'error': 'Index not ready'})
            return
        detail = _get_detail(type_name, number)
        if detail is None:
            self.send_error(404)
            return
        self._json(detail)

    def _serve_file(self, path, content_type):
        with path.open("rb") as f:
            content = f.read()
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', len(content))
        self.end_headers()
        self.wfile.write(content)

    def _json(self, data):
        content = json.dumps(data, default=str).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', len(content))
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, fmt, *args):
        pass  # suppress per-request logging


def main():
    global DATA_DIR, SCRAPED_DIR, FILTERED_DIR, PREPARED_DIR

    parser = argparse.ArgumentParser(description="Serve the collector review UI.")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR))
    args = parser.parse_args()

    DATA_DIR = Path(args.data_dir)
    SCRAPED_DIR = DATA_DIR / "01_scraped"
    FILTERED_DIR = DATA_DIR / "02_filtered"
    PREPARED_DIR = DATA_DIR / "03_prepared_embeddings"

    # Build index in a daemon thread so the server starts immediately
    t = threading.Thread(target=_build_index, daemon=True)
    t.start()

    server = HTTPServer(('', args.port), ReviewHandler)
    print(f"Review server → http://localhost:{args.port}")
    print("Building index in background (may take ~60–90s for full dataset)…")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")


if __name__ == '__main__':
    main()
