import os
import io
import csv
import tempfile
import zipfile
from datetime import datetime
from flask import Flask, request, jsonify, send_file, Response
from pypdf import PdfReader, PdfWriter
from PIL import Image
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4, letter, landscape
from pdf2image import convert_from_bytes

app = Flask(__name__, static_folder='.', static_url_path='')
UPLOAD_DIR = tempfile.mkdtemp()

# ── ACTIVITY LOG ──────────────────────────────────────────────
LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'SmartPDF_TOOLKIT_log.csv')

def init_log():
    """Create log file with header if it doesn't exist."""
    if not os.path.exists(LOG_FILE):
        with open(LOG_FILE, 'w', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            writer.writerow([
                'Date', 'Time', 'Tool Used',
                'File Name(s)', 'File Size', 'Files Processed', 'Status'
            ])

def log_activity(tool, filenames, file_size_bytes, num_files, status='Success'):
    """Append one row to the CSV log."""
    init_log()
    now       = datetime.now()
    date_str  = now.strftime('%Y-%m-%d')
    time_str  = now.strftime('%H:%M:%S')

    # Format file size nicely
    if file_size_bytes < 1024:
        size_label = f'{file_size_bytes} B'
    elif file_size_bytes < 1024 * 1024:
        size_label = f'{file_size_bytes/1024:.1f} KB'
    else:
        size_label = f'{file_size_bytes/1024/1024:.1f} MB'

    # Shorten filenames if multiple
    names = ', '.join(filenames) if filenames else '—'
    if len(names) > 80:
        names = names[:77] + '...'

    with open(LOG_FILE, 'a', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow([
            date_str, time_str, tool,
            names, size_label, num_files, status
        ])

init_log()
# ─────────────────────────────────────────────────────────────

def add_cors(response):
    response.headers['Access-Control-Allow-Origin'] = '*'
    response.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
    response.headers['Access-Control-Allow-Headers'] = 'Content-Type, Accept'
    return response

@app.after_request
def after_request(response):
    return add_cors(response)

@app.route('/', methods=['GET'])
def index():
    return send_file('index.html')

@app.route('/api/images-to-pdf', methods=['POST', 'OPTIONS'])
def images_to_pdf():
    if request.method == 'OPTIONS':
        return add_cors(Response(status=200))
    files = request.files.getlist('images')
    page_size_name = request.form.get('page_size', 'A4')
    orientation = request.form.get('orientation', 'portrait')
    fit_mode = request.form.get('fit_mode', 'fit')
    if not files:
        return jsonify({'error': 'No images provided'}), 400
    page_size = A4 if page_size_name == 'A4' else letter
    if orientation == 'landscape':
        page_size = landscape(page_size)
    pdf_buffer = io.BytesIO()
    c = canvas.Canvas(pdf_buffer, pagesize=page_size)
    pw, ph = page_size
    for file in files:
        img_data = file.read()
        img = Image.open(io.BytesIO(img_data))
        if img.mode in ('RGBA', 'P', 'LA'):
            bg = Image.new('RGB', img.size, (255, 255, 255))
            if img.mode == 'P':
                img = img.convert('RGBA')
            if img.mode in ('RGBA', 'LA'):
                bg.paste(img, mask=img.split()[-1])
            else:
                bg.paste(img)
            img = bg
        elif img.mode != 'RGB':
            img = img.convert('RGB')
        iw, ih = img.size
        if fit_mode == 'fit':
            ratio = min(pw / iw, ph / ih)
            nw, nh = iw * ratio, ih * ratio
            x = (pw - nw) / 2
            y = (ph - nh) / 2
        elif fit_mode == 'fill':
            ratio = max(pw / iw, ph / ih)
            nw, nh = iw * ratio, ih * ratio
            x = (pw - nw) / 2
            y = (ph - nh) / 2
        else:
            nw, nh = min(iw, pw), min(ih, ph)
            x = (pw - nw) / 2
            y = (ph - nh) / 2
        tmp = tempfile.NamedTemporaryFile(suffix='.jpg', delete=False)
        img.save(tmp.name, 'JPEG', quality=95)
        tmp.close()
        c.drawImage(tmp.name, x, y, nw, nh)
        c.showPage()
        os.unlink(tmp.name)
    c.save()
    pdf_buffer.seek(0)
    total_size = sum(f.seek(0, 2) or f.tell() for f in files) if files else 0
    log_activity('Images → PDF', [f.filename for f in files], pdf_buffer.seek(0,2) or pdf_buffer.tell(), len(files))
    pdf_buffer.seek(0)
    return send_file(pdf_buffer, mimetype='application/pdf', as_attachment=True, download_name='smartpdf_output.pdf')

@app.route('/api/merge-pdf', methods=['POST', 'OPTIONS'])
def merge_pdf():
    if request.method == 'OPTIONS':
        return add_cors(Response(status=200))
    files = request.files.getlist('pdfs')
    if len(files) < 2:
        return jsonify({'error': 'At least 2 PDFs required'}), 400
    writer = PdfWriter()
    for file in files:
        reader = PdfReader(io.BytesIO(file.read()))
        for page in reader.pages:
            writer.add_page(page)
    buf = io.BytesIO()
    writer.write(buf)
    buf.seek(0)
    log_activity('Merge PDF', [f.filename for f in files], buf.seek(0,2) or buf.tell(), len(files))
    buf.seek(0)
    return send_file(buf, mimetype='application/pdf', as_attachment=True, download_name='merged.pdf')

@app.route('/api/split-pdf', methods=['POST', 'OPTIONS'])
def split_pdf():
    if request.method == 'OPTIONS':
        return add_cors(Response(status=200))
    file = request.files.get('pdf')
    split_type = request.form.get('split_type', 'all')
    pages_input = request.form.get('pages', '')
    if not file:
        return jsonify({'error': 'No PDF provided'}), 400
    reader = PdfReader(io.BytesIO(file.read()))
    total = len(reader.pages)
    if split_type == 'range' and pages_input:
        page_indices = []
        for part in pages_input.split(','):
            part = part.strip()
            if '-' in part:
                start, end = part.split('-')
                page_indices.extend(range(int(start)-1, min(int(end), total)))
            else:
                idx = int(part) - 1
                if 0 <= idx < total:
                    page_indices.append(idx)
        pages_to_extract = page_indices
    else:
        pages_to_extract = list(range(total))
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for idx in pages_to_extract:
            writer = PdfWriter()
            writer.add_page(reader.pages[idx])
            pdf_buf = io.BytesIO()
            writer.write(pdf_buf)
            zf.writestr(f'page_{idx+1}.pdf', pdf_buf.getvalue())
    zip_buf.seek(0)
    log_activity('Split PDF', [file.filename], zip_buf.seek(0,2) or zip_buf.tell(), len(pages_to_extract))
    zip_buf.seek(0)
    return send_file(zip_buf, mimetype='application/zip', as_attachment=True, download_name='split_pages.zip')

@app.route('/api/rotate-pdf', methods=['POST', 'OPTIONS'])
def rotate_pdf():
    if request.method == 'OPTIONS':
        return add_cors(Response(status=200))
    file = request.files.get('pdf')
    angle = int(request.form.get('angle', 90))
    if not file:
        return jsonify({'error': 'No PDF provided'}), 400
    reader = PdfReader(io.BytesIO(file.read()))
    writer = PdfWriter()
    for page in reader.pages:
        page.rotate(angle)
        writer.add_page(page)
    buf = io.BytesIO()
    writer.write(buf)
    buf.seek(0)
    log_activity('Rotate PDF', [file.filename], buf.seek(0,2) or buf.tell(), len(list(reader.pages)))
    buf.seek(0)
    return send_file(buf, mimetype='application/pdf', as_attachment=True, download_name='rotated.pdf')

@app.route('/api/compress-pdf', methods=['POST', 'OPTIONS'])
def compress_pdf():
    if request.method == 'OPTIONS':
        return add_cors(Response(status=200))

    try:
        file = request.files.get('pdf')
        if not file:
            return jsonify({'error': 'No PDF provided'}), 400

        data = file.read()
        reader = PdfReader(io.BytesIO(data))
        writer = PdfWriter()

        for page in reader.pages:
            try:
                page.compress_content_streams()
            except Exception:
                pass
            writer.add_page(page)

        writer.compress_identical_objects(remove_identicals=True, remove_orphans=True)

        buf = io.BytesIO()
        writer.write(buf)
        buf.seek(0)

        original_size = len(data)
        compressed_size = len(buf.getvalue())
        savings = round((1 - compressed_size / original_size) * 100, 1)

        resp = send_file(buf, mimetype='application/pdf',
                         as_attachment=True, download_name='compressed.pdf')

        resp.headers['X-Original-Size'] = str(original_size)
        resp.headers['X-Compressed-Size'] = str(compressed_size)
        resp.headers['X-Savings'] = str(savings)
        resp.headers['Access-Control-Expose-Headers'] = 'X-Original-Size, X-Compressed-Size, X-Savings'

        return resp

    except Exception as e:
        print("ERROR:", e)
        return jsonify({'error': str(e)}), 500

@app.route('/api/pdf-info', methods=['POST', 'OPTIONS'])
def pdf_info():
    if request.method == 'OPTIONS':
        return add_cors(Response(status=200))
    file = request.files.get('pdf')
    if not file:
        return jsonify({'error': 'No PDF provided'}), 400
    data = file.read()
    reader = PdfReader(io.BytesIO(data))
    meta = reader.metadata or {}
    info = {
        'pages': len(reader.pages),
        'size_bytes': len(data),
        'size_kb': round(len(data) / 1024, 1),
        'title': meta.get('/Title', 'Unknown'),
        'author': meta.get('/Author', 'Unknown'),
        'creator': meta.get('/Creator', 'Unknown'),
        'encrypted': reader.is_encrypted,
    }
    if reader.pages:
        page = reader.pages[0]
        box = page.mediabox
        info['width_pt'] = float(box.width)
        info['height_pt'] = float(box.height)
        info['width_mm'] = round(float(box.width) * 0.352778, 1)
        info['height_mm'] = round(float(box.height) * 0.352778, 1)
    log_activity('PDF Info', [file.filename], len(data), 1)
    return jsonify(info)

@app.route('/api/password-pdf', methods=['POST', 'OPTIONS'])
def password_pdf():
    if request.method == 'OPTIONS':
        return add_cors(Response(status=200))
    file = request.files.get('pdf')
    password = request.form.get('password', '')
    action = request.form.get('action', 'encrypt')
    if not file:
        return jsonify({'error': 'No PDF provided'}), 400
    data = file.read()
    reader = PdfReader(io.BytesIO(data))
    if action == 'decrypt':
        if reader.is_encrypted:
            if not reader.decrypt(password):
                return jsonify({'error': 'Wrong password'}), 400
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    if action == 'encrypt' and password:
        writer.encrypt(password)
    buf = io.BytesIO()
    writer.write(buf)
    buf.seek(0)
    fname = 'decrypted.pdf' if action == 'decrypt' else 'protected.pdf'
    log_activity(f'Password PDF ({action})', [file.filename], buf.seek(0,2) or buf.tell(), 1)
    buf.seek(0)
    return send_file(buf, mimetype='application/pdf', as_attachment=True, download_name=fname)

@app.route('/api/pdf-to-images', methods=['POST', 'OPTIONS'])
def pdf_to_images():
    if request.method == 'OPTIONS':
        return add_cors(Response(status=200))

    file = request.files.get('pdf')
    img_format = request.form.get('format', 'JPEG').upper()
    dpi = int(request.form.get('dpi', 150))
    page_range = request.form.get('pages', 'all')

    if not file:
        return jsonify({'error': 'No PDF provided'}), 400

    # Clamp DPI to safe range
    dpi = max(72, min(dpi, 300))

    if img_format not in ('JPEG', 'PNG'):
        img_format = 'JPEG'

    pdf_bytes = file.read()

    # Parse page range
    reader = PdfReader(io.BytesIO(pdf_bytes))
    total_pages = len(reader.pages)

    if page_range == 'all':
        first_page = 1
        last_page = total_pages
    else:
        try:
            parts = page_range.split('-')
            first_page = int(parts[0].strip())
            last_page = int(parts[1].strip()) if len(parts) > 1 else first_page
            first_page = max(1, min(first_page, total_pages))
            last_page = max(first_page, min(last_page, total_pages))
        except Exception:
            first_page = 1
            last_page = total_pages

    # Convert PDF pages to images
    images = convert_from_bytes(
        pdf_bytes,
        dpi=dpi,
        first_page=first_page,
        last_page=last_page,
        fmt=img_format.lower()
    )

    ext = 'jpg' if img_format == 'JPEG' else 'png'
    mime = 'image/jpeg' if img_format == 'JPEG' else 'image/png'

    # Single page — return image directly
    if len(images) == 1:
        buf = io.BytesIO()
        images[0].save(buf, format=img_format, quality=92 if img_format == 'JPEG' else None)
        buf.seek(0)
        log_activity('PDF → Images', [file.filename], buf.seek(0,2) or buf.tell(), 1)
        buf.seek(0)
        return send_file(buf, mimetype=mime, as_attachment=True,
                         download_name=f'page_1.{ext}')

    # Multiple pages — zip them
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for i, img in enumerate(images):
            page_num = first_page + i
            img_buf = io.BytesIO()
            img.save(img_buf, format=img_format, quality=92 if img_format == 'JPEG' else None)
            zf.writestr(f'page_{page_num:03d}.{ext}', img_buf.getvalue())

    zip_buf.seek(0)
    log_activity('PDF → Images', [file.filename], zip_buf.seek(0,2) or zip_buf.tell(), len(images))
    zip_buf.seek(0)
    return send_file(zip_buf, mimetype='application/zip',
                     as_attachment=True, download_name='pdf_images.zip')


@app.route('/api/pdf-to-handwriting', methods=['POST', 'OPTIONS'])
def pdf_to_handwriting():
    if request.method == 'OPTIONS':
        return add_cors(Response(status=200))

    file = request.files.get('pdf')
    if not file:
        return jsonify({'error': 'No PDF provided'}), 400

    import random
    import pdfplumber
    from PIL import Image, ImageDraw, ImageFont

    # ── Settings ──
    DPI          = 150
    PW           = int(8.27 * DPI)
    PH           = int(11.69 * DPI)
    MARGIN_LEFT  = 140
    MARGIN_TOP   = 90
    MARGIN_RIGHT = 70
    LINE_H       = 54
    FONT_SIZE    = 27
    INK          = (25, 55, 175)
    PAPER_BG     = (248, 247, 255)
    RULE_COLOR   = (170, 190, 230)
    MARGIN_LINE  = (215, 95, 95)
    FONT_PATH    = '/usr/share/fonts/truetype/crosextra/Caladea-Italic.ttf'

    rng = random.Random(7)

    def make_page():
        img  = Image.new('RGB', (PW, PH), PAPER_BG)
        draw = ImageDraw.Draw(img)
        for y in range(MARGIN_TOP + LINE_H, PH - 40, LINE_H):
            draw.line([(MARGIN_LEFT - 15, y), (PW - MARGIN_RIGHT, y)],
                      fill=RULE_COLOR, width=1)
        draw.line([(MARGIN_LEFT - 25, 30), (MARGIN_LEFT - 25, PH - 30)],
                  fill=MARGIN_LINE, width=2)
        draw.line([(30, MARGIN_TOP - 5), (PW - 30, MARGIN_TOP - 5)],
                  fill=RULE_COLOR, width=1)
        return img

    def render_word(word, size, angle):
        fnt  = ImageFont.truetype(FONT_PATH, size)
        bbox = fnt.getbbox(word)
        w    = bbox[2] - bbox[0] + 20
        h    = bbox[3] - bbox[1] + 20
        tmp  = Image.new('RGBA', (w, h), (0, 0, 0, 0))
        ImageDraw.Draw(tmp).text((8, 8), word, font=fnt, fill=INK + (255,))
        return tmp.rotate(angle, resample=Image.BICUBIC, expand=True), fnt

    # ── Extract text from PDF ──
    pdf_bytes = file.read()
    paragraphs = []
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page in pdf.pages:
            text = page.extract_text()
            if text:
                for line in text.split('\n'):
                    paragraphs.append(line.strip())
                paragraphs.append('')   # paragraph gap between pages

    if not paragraphs or all(p == '' for p in paragraphs):
        return jsonify({'error': 'No text found in PDF. It may be a scanned image PDF.'}), 400

    # ── Render pages ──
    pages       = []
    img         = make_page()
    cursor_x    = MARGIN_LEFT
    cursor_y    = MARGIN_TOP + 8
    lines_used  = 0
    max_lines   = (PH - MARGIN_TOP - 60) // LINE_H

    def new_page():
        nonlocal img, cursor_x, cursor_y, lines_used
        pages.append(img)
        img        = make_page()
        cursor_x   = MARGIN_LEFT
        cursor_y   = MARGIN_TOP + 8
        lines_used = 0

    for para in paragraphs:
        if not para:
            cursor_y  += LINE_H
            cursor_x   = MARGIN_LEFT
            lines_used += 1
            if lines_used >= max_lines:
                new_page()
            continue

        words = para.split()
        for word in words:
            sz      = FONT_SIZE + rng.randint(-1, 1)
            angle   = rng.uniform(-0.7, 0.7)
            jitter  = rng.randint(-2, 2)
            fnt     = ImageFont.truetype(FONT_PATH, sz)
            bbox    = fnt.getbbox(word + ' ')
            word_w  = bbox[2] - bbox[0]

            if cursor_x + word_w > PW - MARGIN_RIGHT:
                cursor_y  += LINE_H
                cursor_x   = MARGIN_LEFT
                lines_used += 1

            if lines_used >= max_lines or cursor_y + LINE_H > PH - 50:
                new_page()

            wimg, _ = render_word(word + ' ', sz, angle)
            img.paste(wimg, (cursor_x - 8, cursor_y + jitter - 8), wimg)
            cursor_x += word_w

        cursor_y  += LINE_H
        cursor_x   = MARGIN_LEFT
        lines_used += 1
        if lines_used >= max_lines:
            new_page()

    pages.append(img)

    # ── Convert PIL images → PDF ──
    pdf_buf = io.BytesIO()
    if len(pages) == 1:
        pages[0].save(pdf_buf, format='PDF', resolution=DPI)
    else:
        pages[0].save(pdf_buf, format='PDF', resolution=DPI,
                      save_all=True, append_images=pages[1:])

    pdf_buf.seek(0)
    log_activity('PDF → Handwriting', [file.filename], pdf_buf.seek(0,2) or pdf_buf.tell(), len(pages))
    pdf_buf.seek(0)
    return send_file(pdf_buf, mimetype='application/pdf',
                     as_attachment=True, download_name='handwritten_notes.pdf')


if __name__ == '__main__':
    print("=" * 50)
    print("  SMARTPDF TOOLKIT - PDF Tools Server")
    print("  Open browser: http://localhost:5050")
    print("=" * 50)
    if __name__ == "__main__":
    app.run(host="0.0.0.0", port=10000)