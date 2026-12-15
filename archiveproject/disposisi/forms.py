from django import forms
from django.core.files.uploadedfile import UploadedFile
from django.utils.html import escape, strip_tags
from django.utils import timezone
from datetime import date
from html import unescape
from html.parser import HTMLParser
import re
import json
from PIL import Image, UnidentifiedImageError
from .models import Disposisi

MAX_UPLOAD_SIZE = 10 * 1024 * 1024
ALLOWED_CONTENT_TYPES = {
    "application/pdf",
    "image/jpeg",
    "image/png",
}
ALLOWED_IMAGE_FORMATS = {"JPEG", "PNG"}


class DisposisiRichTextSanitizer(HTMLParser):
    """Keep the small formatting subset supported by the disposition editor."""

    allowed_tags = {
        "p", "div", "br", "strong", "b", "em", "i", "u",
        "ul", "ol", "li", "blockquote", "h2", "h3", "svg", "path",
    }
    blocked_tags = {"script", "style", "iframe", "object", "embed"}
    alignment_pattern = re.compile(
        r"^\s*text-align\s*:\s*(left|center|right|justify)\s*;?\s*$",
        re.IGNORECASE,
    )
    signature_path_pattern = re.compile(r"^[MLQmlq0-9.,\s-]+$")
    signature_viewbox_pattern = re.compile(
        r"^0(?:\.0+)?\s+0(?:\.0+)?\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)$"
    )

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.blocked_depth = 0
        self.inside_signature = False

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in self.blocked_tags:
            self.blocked_depth += 1
            return
        if self.blocked_depth or tag not in self.allowed_tags:
            return

        if tag == "svg":
            attribute_map = {name: value for name, value in attrs}
            viewbox_match = self.signature_viewbox_pattern.fullmatch(
                (attribute_map.get("viewbox") or "").strip()
            )
            if (
                not self.inside_signature
                and attribute_map.get("data-signature-overlay") == "true"
                and viewbox_match
            ):
                width = float(viewbox_match.group(1))
                height = float(viewbox_match.group(2))
                signature_layout = attribute_map.get("data-signature-layout")
                is_positioned = signature_layout in {"inline", "positioned"}
                is_flow = signature_layout == "flow"
                is_edge = signature_layout == "edge"
                is_date_signature = signature_layout in {"above-date", "below-date"}
                minimum_size = 10 if (is_positioned or is_flow or is_edge or is_date_signature) else 100
                if not (
                    minimum_size <= width <= 4000
                    and minimum_size <= height <= 4000
                ):
                    return
                inline_attributes = ""
                preserve_aspect_ratio = "xMidYMax meet"
                if is_flow or is_edge or is_date_signature:
                    try:
                        display_width = float(attribute_map["data-signature-width"])
                        display_height = float(attribute_map["data-signature-height"])
                        edge_top = float(attribute_map["data-signature-top"]) if is_edge else None
                    except (KeyError, TypeError, ValueError):
                        return
                    if not (
                        10 <= display_width <= 300
                        and 10 <= display_height <= 180
                        and (not is_edge or 0 <= edge_top <= 100)
                    ):
                        return
                    preserve_aspect_ratio = "xMinYMin meet"
                    if is_edge:
                        inline_attributes = (
                            ' data-signature-layout="edge"'
                            f' data-signature-width="{display_width:g}"'
                            f' data-signature-height="{display_height:g}"'
                            f' data-signature-top="{edge_top:g}"'
                            f' style="position: absolute; width: {display_width:g}px; '
                            f'height: {display_height:g}px; right: 0; top: {edge_top:g}%"'
                        )
                    elif is_date_signature:
                        inline_attributes = (
                            f' data-signature-layout="{signature_layout}"'
                            f' data-signature-width="{display_width:g}"'
                            f' data-signature-height="{display_height:g}"'
                            f' style="width: {display_width:g}px; height: {display_height:g}px"'
                        )
                    else:
                        inline_attributes = (
                            ' data-signature-layout="flow"'
                            f' data-signature-width="{display_width:g}"'
                            f' data-signature-height="{display_height:g}"'
                            f' style="width: {display_width:g}px; '
                            f'height: {display_height:g}px"'
                        )
                elif is_positioned:
                    numeric_values = {}
                    for name in (
                        "data-signature-width",
                        "data-signature-height",
                        "data-signature-margin-left",
                        "data-signature-margin-top",
                        "data-signature-origin-x",
                        "data-signature-origin-y",
                    ):
                        try:
                            numeric_values[name] = float(attribute_map[name])
                        except (KeyError, TypeError, ValueError):
                            return
                    display_width = numeric_values["data-signature-width"]
                    display_height = numeric_values["data-signature-height"]
                    margin_left = numeric_values["data-signature-margin-left"]
                    margin_top = numeric_values["data-signature-margin-top"]
                    origin_x = numeric_values["data-signature-origin-x"]
                    origin_y = numeric_values["data-signature-origin-y"]
                    if not (
                        10 <= display_width <= 760
                        and 10 <= display_height <= 700
                        and 0 <= margin_left <= 760
                        and 0 <= margin_top <= 700
                        and 0 <= origin_x <= 4000
                        and 0 <= origin_y <= 4000
                    ):
                        return
                    preserve_aspect_ratio = "xMinYMin meet"
                    inline_attributes = (
                        ' data-signature-layout="positioned"'
                        f' data-signature-width="{display_width:g}"'
                        f' data-signature-height="{display_height:g}"'
                        f' data-signature-margin-left="{margin_left:g}"'
                        f' data-signature-margin-top="{margin_top:g}"'
                        f' data-signature-origin-x="{origin_x:g}"'
                        f' data-signature-origin-y="{origin_y:g}"'
                        f' style="position: absolute; width: {display_width:g}px; '
                        f'height: {display_height:g}px; left: {origin_x:g}px; '
                        f'top: {origin_y:g}px"'
                    )
                self.parts.append(
                    f'<svg viewBox="0 0 {width:g} {height:g}" '
                    'data-signature-overlay="true"'
                    f'{inline_attributes} preserveAspectRatio="{preserve_aspect_ratio}" role="img" '
                    'aria-label="Tanda tangan digital">'
                )
                self.inside_signature = True
            return

        if tag == "path":
            path_data = next((value for name, value in attrs if name == "d"), "")
            if (
                self.inside_signature
                and 0 < len(path_data) <= 20000
                and self.signature_path_pattern.fullmatch(path_data)
            ):
                self.parts.append(
                    f'<path d="{path_data}" fill="none" stroke="#111827" '
                    'stroke-width="3" stroke-linecap="round" '
                    'stroke-linejoin="round" />'
                )
            return

        if self.inside_signature:
            return

        safe_attributes = ""
        if tag in {"p", "div", "h2", "h3", "blockquote"}:
            style = next((value for name, value in attrs if name == "style"), "")
            match = self.alignment_pattern.fullmatch(style or "")
            if match:
                safe_attributes = f' style="text-align: {match.group(1).lower()}"'

        self.parts.append(f"<{tag}{safe_attributes}>")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in self.blocked_tags:
            if self.blocked_depth:
                self.blocked_depth -= 1
            return
        if tag == "path":
            return
        if tag == "svg":
            if self.inside_signature:
                self.parts.append("</svg>")
                self.inside_signature = False
            return
        if self.inside_signature:
            return
        if not self.blocked_depth and tag in self.allowed_tags and tag != "br":
            self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        if not self.blocked_depth and not self.inside_signature:
            self.parts.append(escape(data))

    def get_html(self):
        if self.inside_signature:
            self.parts.append("</svg>")
            self.inside_signature = False
        return "".join(self.parts).strip()


def sanitize_disposisi_rich_text(value):
    sanitizer = DisposisiRichTextSanitizer()
    sanitizer.feed(value or "")
    sanitizer.close()
    return sanitizer.get_html()


def validate_uploaded_document(uploaded_file):
    if not uploaded_file:
        return uploaded_file
    if not isinstance(uploaded_file, UploadedFile):
        return uploaded_file

    if uploaded_file.size > MAX_UPLOAD_SIZE:
        raise forms.ValidationError("Ukuran maksimal file adalah 10 MB.")

    content_type = getattr(uploaded_file, "content_type", None)
    if content_type not in ALLOWED_CONTENT_TYPES:
        raise forms.ValidationError("Format file tidak diizinkan (PDF / JPG / PNG).")

    header = uploaded_file.read(8)
    uploaded_file.seek(0)
    if content_type == "application/pdf":
        if not header.startswith(b"%PDF-"):
            raise forms.ValidationError("Isi file bukan PDF yang valid.")
        return uploaded_file

    try:
        image = Image.open(uploaded_file)
        image.verify()
        image_format = image.format
    except (UnidentifiedImageError, OSError, ValueError):
        raise forms.ValidationError("Isi file gambar tidak valid.")
    finally:
        uploaded_file.seek(0)

    if image_format not in ALLOWED_IMAGE_FORMATS:
        raise forms.ValidationError("Format gambar tidak diizinkan.")
    return uploaded_file

class DisposisiForm(forms.ModelForm):
    signature_destination = forms.ChoiceField(
        label='Tanda tangan surat',
        choices=[('', 'Tidak perlu tanda tangan'), *Disposisi.LETTER_SIGNER_CHOICES],
        required=False,
    )

    def save(self, commit=True):
        instance = super().save(commit=False)
        if instance.document_type == 'nota_dinas':
            instance.nomor_surat = ''
        if instance.document_type in Disposisi.SIMPLE_ARCHIVE_TYPES:
            instance.tanggal_surat_diterima = None
            if 'signature_destination' in self.cleaned_data:
                instance.tujuan = self.cleaned_data['signature_destination']
                instance.status_pengajuan = 'DIBUAT' if instance.tujuan else 'SELESAI'
        if instance.document_type == 'surat_tugas_kuasa':
            instance.lampiran = ''
            instance.tembusan = ''
        if commit:
            instance.save()
            self.save_m2m()
        return instance

    class Meta:
        model = Disposisi
        fields = [
            "tanggal_surat_diterima",
            #"nomor_agenda",
            "tanggal_surat",
            "nomor_surat",
            "klasifikasi",
            "pengirim",
            "kepada",
            "jenis_surat",
            "lampiran",
            "tujuan",
            "tembusan",
            "perihal",
            "petunjuk_no_surat_lain",
            "keterangan",
            "dokumen_surat_masuk",
            "dokumen_disposisi"
        ]

        widgets = {
            "tanggal_surat_diterima": forms.DateInput(attrs={"type": "date"}),
            "tanggal_surat": forms.DateInput(attrs={"type": "date"}),
            "perihal": forms.Textarea(attrs={"rows": 4}),
            "petunjuk_no_surat_lain": forms.Textarea(attrs={"rows": 3}),
            "keterangan": forms.Textarea(attrs={"rows": 3}),
        }
        labels = {
            "tanggal_surat_diterima": "Tanggal Surat Diterima",
            "tanggal_surat": "Tanggal Surat",
            "nomor_surat": "Nomor Surat",
            "klasifikasi": "Klasifikasi",
            "pengirim": "Pengirim",
            "kepada": "Kepada",
            "jenis_surat": "Jenis Surat",
            "lampiran": "Lampiran",
            "tujuan": "Tujuan",
            "tembusan": "Tembusan",
            "perihal": "Perihal",
            "petunjuk_no_surat_lain": "Pembuat Surat",
            "keterangan": "Pengirim Surat",
            "dokumen_surat_masuk": "Dokumen Surat Masuk",
        }
        error_messages = {
            "tanggal_surat_diterima": {
                "required": "Tanggal surat diterima wajib diisi.",
            },
            "tanggal_surat": {"required": "Tanggal surat wajib diisi."},
            "nomor_surat": {"required": "Nomor surat wajib diisi."},
            "pengirim": {"required": "Pengirim wajib diisi."},
            "lampiran": {"required": "Lampiran wajib diisi."},
            "tujuan": {"required": "Tujuan wajib dipilih."},
            "tembusan": {"required": "Tembusan wajib diisi."},
            "perihal": {"required": "Perihal wajib diisi."},
            "dokumen_surat_masuk": {
                "required": "Dokumen surat masuk wajib diunggah.",
            },
        }

    def __init__(self, *args, document_type=None, **kwargs):
        super().__init__(*args, **kwargs)
        if document_type is not None:
            self.instance.document_type = document_type
        if self.instance.document_type == 'nota_dinas':
            self.fields.pop('nomor_surat', None)
        if self.instance.document_type not in {'surat_masuk', 'nota_dinas', 'surat_keluar'}:
            self.fields.pop('klasifikasi', None)
        if self.instance.document_type in Disposisi.SIMPLE_ARCHIVE_TYPES:
            self.fields.pop('tanggal_surat_diterima', None)
            self.fields.pop('tujuan', None)
            self.fields.pop('nomor_surat', None)
        if self.instance.document_type in Disposisi.SIMPLE_ARCHIVE_TYPES and (
            not self.instance.pk or self.instance.status_pengajuan == 'DIBUAT'
        ):
            self.initial['signature_destination'] = self.instance.tujuan
        else:
            self.fields.pop('signature_destination')
        if self.instance.document_type == 'surat_keluar':
            self.fields['pengirim'].label = 'Kepada Yth.'
            self.fields.pop('kepada', None)
            self.fields.pop('jenis_surat', None)
        elif self.instance.document_type == 'surat_tugas_kuasa':
            self.fields['pengirim'].label = 'Dari'
            self.fields.pop('lampiran', None)
            self.fields.pop('tembusan', None)
            self.fields.pop('klasifikasi', None)
            self.fields['kepada'].required = True
            self.fields['jenis_surat'].required = True
        else:
            self.fields.pop('kepada', None)
            self.fields.pop('jenis_surat', None)
            self.fields.pop('petunjuk_no_surat_lain', None)
            self.fields.pop('keterangan', None)
        label = self.instance.document_label
        if 'tanggal_surat_diterima' in self.fields:
            self.fields['tanggal_surat_diterima'].required = True
        self.fields['tanggal_surat'].required = True
        self.fields['dokumen_surat_masuk'].label = f'Dokumen {label}'
        self.fields['dokumen_surat_masuk'].required = (
            self.instance.document_type not in {'surat_masuk', 'surat_keluar'}
            and self.instance.pk is None
        )
        if self.fields['dokumen_surat_masuk'].required:
            self.fields['dokumen_surat_masuk'].error_messages['required'] = (
                f'Dokumen {label.lower()} wajib diunggah.'
            )

    def clean_dokumen_surat_masuk(self):
        file = self.cleaned_data.get('dokumen_surat_masuk')

        if file and not file.name.lower().endswith(
                ('.pdf', '.jpg', '.jpeg', '.png')
        ):
            raise forms.ValidationError(
                "Format file tidak diizinkan (PDF / JPG / PNG)."
            )

        return validate_uploaded_document(file)

    def clean_dokumen_disposisi(self):
        return validate_uploaded_document(
            self.cleaned_data.get("dokumen_disposisi")
        )

    def clean(self):
        cleaned_data = super().clean()
        tanggal_diterima = cleaned_data.get("tanggal_surat_diterima")
        tanggal_surat = cleaned_data.get("tanggal_surat")

        if tanggal_diterima and tanggal_surat:
            if tanggal_diterima < tanggal_surat:
                raise forms.ValidationError(
                    "Tanggal surat diterima tidak boleh lebih lama dari tanggal surat."
                )

        return cleaned_data


class ImportedArchiveForm(forms.ModelForm):
    disposisi_text = forms.CharField(
        required=False,
        label='Isi Disposisi',
        widget=forms.Textarea(attrs={'rows': 5}),
    )

    class Meta:
        model = Disposisi
        fields = [
            'tanggal_surat_diterima', 'id_agenda', 'nomor_agenda',
            'tanggal_surat', 'nomor_surat', 'klasifikasi', 'pengirim', 'kepada', 'jenis_surat', 'lampiran',
            'tujuan', 'tembusan', 'perihal', 'petunjuk_no_surat_lain',
            'keterangan', 'tujuan_disposisi',
            'source_document_url', 'source_cover_url',
            'dokumen_surat_masuk',
        ]
        widgets = {
            'tanggal_surat_diterima': forms.DateInput(attrs={'type': 'date'}),
            'tanggal_surat': forms.DateInput(attrs={'type': 'date'}),
            'perihal': forms.Textarea(attrs={'rows': 4}),
            'petunjuk_no_surat_lain': forms.Textarea(attrs={'rows': 4}),
            'keterangan': forms.Textarea(attrs={'rows': 4}),
            'tujuan_disposisi': forms.Textarea(attrs={'rows': 3}),
        }
        labels = {
            'tanggal_surat_diterima': 'Tanggal Diterima',
            'id_agenda': 'Nomor Agenda Singkat',
            'nomor_agenda': 'Nomor Agenda Lengkap',
            'tanggal_surat': 'Tanggal Surat',
            'nomor_surat': 'Nomor Surat',
            'klasifikasi': 'Klasifikasi',
            'pengirim': 'Pengirim / Dari',
            'kepada': 'Kepada',
            'jenis_surat': 'Jenis Surat',
            'lampiran': 'Lampiran',
            'tujuan': 'Tujuan',
            'tembusan': 'Tembusan',
            'perihal': 'Perihal / Isi Surat',
            'petunjuk_no_surat_lain': 'Petunjuk No Surat Yang Lain',
            'keterangan': 'Keterangan',
            'tujuan_disposisi': 'Kepada / Tujuan Disposisi',
            'source_document_url': 'Link Dokumen',
            'source_cover_url': 'Link Baju Surat',
            'dokumen_surat_masuk': 'Unggah Dokumen',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.document_type == 'nota_dinas':
            self.fields.pop('nomor_surat', None)
        if self.instance.document_type not in {'surat_masuk', 'nota_dinas', 'surat_keluar'}:
            self.fields.pop('klasifikasi', None)
        if self.instance.document_type in Disposisi.SIMPLE_ARCHIVE_TYPES:
            for name in ('tanggal_surat_diterima', 'tujuan', 'tujuan_disposisi', 'disposisi_text', 'source_cover_url'):
                self.fields.pop(name, None)
            self.fields['petunjuk_no_surat_lain'].label = 'Pembuat Surat'
            self.fields['keterangan'].label = 'Pengirim Surat'
        if self.instance.document_type == 'surat_keluar':
            self.fields['pengirim'].label = 'Kepada Yth.'
            self.fields.pop('kepada', None)
            self.fields.pop('jenis_surat', None)
        elif self.instance.document_type == 'surat_tugas_kuasa':
            self.fields['pengirim'].label = 'Dari'
            for name in ('lampiran', 'tembusan', 'klasifikasi'):
                self.fields.pop(name, None)
        else:
            self.fields.pop('kepada', None)
            self.fields.pop('jenis_surat', None)
        for field in self.fields.values():
            field.required = False
        if 'tujuan' in self.fields:
            self.fields['tujuan'].choices = [('', 'Belum ditentukan')] + list(Disposisi.TUJUAN_CHOICES)
        if not self.is_bound and 'disposisi_text' in self.fields:
            plain_text = re.sub(r'<br\s*/?>', '\n', self.instance.isi_disposisi or '', flags=re.IGNORECASE)
            plain_text = re.sub(r'</p>', '\n', plain_text, flags=re.IGNORECASE)
            self.fields['disposisi_text'].initial = unescape(strip_tags(plain_text)).strip()

    def clean_dokumen_surat_masuk(self):
        return validate_uploaded_document(self.cleaned_data.get('dokumen_surat_masuk'))

    def clean_nomor_agenda(self):
        number = self.cleaned_data.get('nomor_agenda', '').strip()
        if (
            number and self.instance.document_type in Disposisi.SIMPLE_ARCHIVE_TYPES
            and not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', number)
            and number != self.instance.nomor_agenda
        ):
            raise forms.ValidationError('Gunakan nomor seperti 3 atau 3.1.')
        code = Disposisi.AGENDA_CODES.get(self.instance.document_type)
        if (
            number
            and code
            and f'/{code}/' not in number
        ):
            raise forms.ValidationError(f'Gunakan format nomor/{code}/bulan/tahun.')
        return number

    def clean(self):
        cleaned = super().clean()
        for name in ('source_document_url', 'source_cover_url'):
            url = cleaned.get(name)
            if url and not url.startswith('https://'):
                self.add_error(name, 'Gunakan link HTTPS.')
        return cleaned

    def save(self, commit=True):
        instance = super().save(commit=False)
        if instance.document_type == 'nota_dinas':
            instance.nomor_surat = ''
        if instance.document_type in Disposisi.SIMPLE_ARCHIVE_TYPES:
            instance.tanggal_surat_diterima = None
            instance.tujuan = ''
            instance.tujuan_disposisi = ''
            instance.status_pengajuan = 'SELESAI'
            instance.tipe_disposisi = 'BELUM'
            if instance.document_type == 'surat_tugas_kuasa':
                instance.lampiran = ''
                instance.tembusan = ''
        else:
            content = self.cleaned_data['disposisi_text'].strip()
            instance.isi_disposisi = (
                '<p>' + escape(content).replace('\n', '<br>') + '</p>'
                if content else ''
            )
        if commit:
            instance.save()
            self.save_m2m()
        return instance


class DisposisiUploadForm(forms.ModelForm):
    class Meta:
        model = Disposisi
        fields = ["dokumen_disposisi"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['dokumen_disposisi'].required = True
        self.fields['dokumen_disposisi'].error_messages['required'] = (
            'File disposisi offline wajib diunggah.'
        )

    def clean_dokumen_disposisi(self):
        return validate_uploaded_document(
            self.cleaned_data.get("dokumen_disposisi")
        )


class DisposisiLetterUploadForm(forms.ModelForm):
    class Meta:
        model = Disposisi
        fields = ['dokumen_surat_masuk']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['dokumen_surat_masuk'].required = True

    def clean_dokumen_surat_masuk(self):
        file = self.cleaned_data.get('dokumen_surat_masuk')
        if file and not file.name.lower().endswith(('.pdf', '.jpg', '.jpeg', '.png')):
            raise forms.ValidationError('Format file tidak diizinkan (PDF / JPG / PNG).')
        return validate_uploaded_document(file)


class LetterSignatureForm(forms.Form):
    page = forms.IntegerField(min_value=1)
    strokes = forms.CharField(max_length=100_000)

    def clean_strokes(self):
        invalid_message = 'Bubuhkan tanda tangan pada dokumen sebelum mengirimkannya.'
        try:
            strokes = json.loads(self.cleaned_data['strokes'])
        except (ValueError, RecursionError) as exc:
            raise forms.ValidationError(invalid_message) from exc
        if not isinstance(strokes, list) or not 1 <= len(strokes) <= 100:
            raise forms.ValidationError(invalid_message)
        point_count = 0
        for stroke in strokes:
            if not isinstance(stroke, list) or len(stroke) < 2:
                raise forms.ValidationError(invalid_message)
            point_count += len(stroke)
            if point_count > 4000:
                raise forms.ValidationError(invalid_message)
            for point in stroke:
                if (
                    not isinstance(point, list) or len(point) != 2
                    or not all(type(axis) in (float, int) and 0 <= axis <= 1 for axis in point)
                ):
                    raise forms.ValidationError(invalid_message)
        if not any(point != stroke[0] for stroke in strokes for point in stroke[1:]):
            raise forms.ValidationError(invalid_message)
        return strokes


class OnlineDisposisiIsiForm(forms.ModelForm):
    signature_date = forms.DateField(
        label="Tanggal tanda tangan",
        required=False,
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    suggested_recipients = forms.MultipleChoiceField(
        required=False,
        choices=Disposisi.DIRECTOR_SUGGEST_ROLE_CHOICES,
    )

    def __init__(
        self,
        *args,
        max_layout_units=2400,
        require_signature=False,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.max_layout_units = max_layout_units
        self.require_signature = require_signature

    class Meta:
        model = Disposisi
        fields = ["isi_disposisi"]
        widgets = {"isi_disposisi": forms.HiddenInput()}

    def clean_suggested_recipients(self):
        """Keep Director recommendations separate from Secretary recipients."""
        return list(dict.fromkeys(self.cleaned_data.get("suggested_recipients", [])))

    def clean_signature_date(self):
        return self.cleaned_data.get("signature_date") or timezone.localdate()

    def clean_isi_disposisi(self):
        raw_content = self.cleaned_data.get("isi_disposisi", "")
        if len(raw_content) > 200000:
            raise forms.ValidationError("Isi disposisi terlalu besar.")

        content = sanitize_disposisi_rich_text(raw_content)
        layout_text = re.sub(
            r"<br\s*/?>|</(?:p|div|li|blockquote|h2|h3)>",
            "\n",
            content,
            flags=re.IGNORECASE,
        )
        visible_text = strip_tags(layout_text).replace("&nbsp;", "").strip()
        if not visible_text and "<svg " not in content:
            raise forms.ValidationError("Isi disposisi wajib diisi sebelum dikirim.")
        if self.require_signature and "<svg " not in content:
            raise forms.ValidationError(
                "Tanda tangan wajib digambar sebelum isi disposisi dikirim."
            )
        layout_units = len(visible_text) + (visible_text.count("\n") * 60)
        if layout_units > self.max_layout_units:
            raise forms.ValidationError(
                "Isi disposisi melebihi batas satu halaman A4. Kurangi teks."
            )
        return content


class ShareDisposisiForm(forms.Form):
    recipients = forms.MultipleChoiceField(
        label="Tujuan Bagikan",
        choices=Disposisi.SHARE_ROLE_CHOICES,
        widget=forms.CheckboxSelectMultiple(attrs={
            "class": "mt-1 h-4 w-4 accent-blue-900",
        }),
        error_messages={
            "required": "Pilih minimal satu tujuan disposisi.",
            "invalid_choice": "Tujuan disposisi tidak valid.",
        },
    )
    other_recipient = forms.CharField(
        required=False,
        max_length=255,
        label='Penerima lainnya',
        widget=forms.TextInput(attrs={
            'placeholder': 'Tulis nama atau jabatan penerima',
            'class': 'mt-2 h-10 w-full rounded border border-gray-300 px-3 text-sm',
        }),
    )

    def __init__(
        self,
        *args,
        choices=None,
        include_deadline=True,
        existing_deadline=None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.existing_deadline = existing_deadline
        self.fields["recipients"].choices = (
            choices or Disposisi.ONLINE_SHARE_ROLE_CHOICES
        )

    def clean(self):
        cleaned = super().clean()
        choices = set(cleaned.get('recipients') or [])
        other = (cleaned.get('other_recipient') or '').strip()
        if 'other' in choices and not other:
            self.add_error('other_recipient', 'Tulis penerima lainnya.')
        roles = choices - {'all_kadiv', 'other'}
        if 'all_kadiv' in choices:
            roles.update(Disposisi.ALL_KADIV_ROLES)
        cleaned['recipient_roles'] = sorted(roles)
        cleaned['other_recipient'] = other if 'other' in choices else ''
        return cleaned


class OfflineShareDisposisiForm(ShareDisposisiForm):
    def __init__(self, *args, **kwargs):
        kwargs['choices'] = Disposisi.OFFLINE_SHARE_ROLE_CHOICES
        super().__init__(*args, **kwargs)


class RecipientActivityForm(forms.Form):
    activity_description = forms.CharField(
        label="Tindak Lanjut",
        max_length=2000,
        strip=True,
        widget=forms.Textarea(attrs={
            "rows": 5,
            "placeholder": (
                "Jelaskan tindak lanjut yang telah dilakukan."
            ),
        }),
        error_messages={
            "required": "Tindak lanjut wajib diisi sebelum disposisi diselesaikan.",
            "max_length": "Tindak lanjut maksimal 2.000 karakter.",
        },
    )
    deadline = forms.DateField(
        label="Deadline",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
        error_messages={
            "invalid": "Format deadline tidak valid.",
        },
    )
    follow_up_result = forms.CharField(
        label="Hasil Akhir",
        max_length=2000,
        strip=True,
        widget=forms.Textarea(attrs={
            "rows": 5,
            "placeholder": "Jelaskan hasil akhir dari tindak lanjut tersebut.",
        }),
        error_messages={
            "required": "Hasil akhir wajib diisi.",
            "max_length": "Hasil akhir maksimal 2.000 karakter.",
        },
    )

    def __init__(self, *args, existing_deadline=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.existing_deadline = existing_deadline

    def clean_deadline(self):
        deadline = self.cleaned_data["deadline"] or self.existing_deadline
        if deadline is None:
            raise forms.ValidationError("Deadline tindak lanjut wajib dipilih.")
        if deadline < timezone.localdate() and deadline != self.existing_deadline:
            raise forms.ValidationError("Deadline tidak boleh sebelum hari ini.")
        return deadline
