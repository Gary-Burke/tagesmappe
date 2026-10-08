# legal/utils.py
import hashlib
import logging
import re
from html.parser import HTMLParser

import requests
from django.conf import settings
from django.core import signing
from django.template import TemplateDoesNotExist
from django.template.loader import get_template
from django.utils.translation import gettext_lazy

from .models import LegalTextSnapshot

logger = logging.getLogger(__name__)

# Maintained by IT-Recht Kanzlei. The browser shows them via their
# snippet; the server fetches the same text (settings.LEGAL_TEXT_URLS)
# so it can hash it and keep a snapshot as evidence.
EXTERNAL_DOCS = ("agb", "gdpr")

# Documents we write ourselves. The template source is the text that gets
# hashed, so keep these templates free of template tags and variables.
# Bump the version line in the template whenever the wording changes.
AVV_TEMPLATE = "legal/avv_text.html"
LOCAL_DOCS = {
    "avv": AVV_TEMPLATE,
    "service": "legal/service_description_text.html",
    "gdpr_supplement": "legal/privacy_supplement_text.html",
}

# Single source for the B2B checkbox text: the onboarding template renders
# it and b2b_hash() hashes it. Keep the msgid identical to the existing
# translation entry so the English version keeps working.
B2B_TEXT = gettext_lazy(
    "Ich erkläre, dass ich diese Software ausschließlich für gewerbliche oder "
    "selbstständige berufliche Zwecke (B2B) erwerbe.*"
)

FETCH_TIMEOUT = 5  # seconds
MIN_TEXT_LENGTH = 500  # shorter than this = error page, not a legal text
TOKEN_SALT = "legal-consent-hashes"
TOKEN_MAX_AGE = 2 * 60 * 60  # 2 hours

# IT-Recht adds "Stand: 06.10.2026, 06:16:05" to the page. It is
# generated per request, so it must not be part of the hash.
STAND_RE = re.compile(
    r"Stand:\s*\d{2}\.\d{2}\.\d{4},?\s*\d{2}:\d{2}(?::\d{2})?")


class LegalTextError(Exception):
    """A legal text could not be fetched, read or verified."""


class _TextExtractor(HTMLParser):
    """Collects the visible text of an HTML page."""
    SKIPPED = {"script", "style", "title"}
    BLOCKS = {
        "p", "div", "br", "li", "ul", "ol", "table", "tr", "td", "th",
        "h1", "h2", "h3", "h4", "h5", "h6", "section", "article",
        "header", "footer",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIPPED:
            self._skip_depth += 1
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIPPED:
            if self._skip_depth:
                self._skip_depth -= 1
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip_depth:
            self.parts.append(data)


def normalize_text(text):
    """Same text -> same string, whatever the line endings/whitespace."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\xa0", " ")
    lines = (re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


def extract_text(html, strip_stand=False):
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    text = "".join(parser.parts)
    if strip_stand:
        text = STAND_RE.sub("", text)
    return normalize_text(text)


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def snapshot_text(doc_type, text):
    """Stores the text once per hash and returns the hash."""
    text_hash = sha256_text(text)
    _snapshot, created = LegalTextSnapshot.objects.get_or_create(
        text_hash=text_hash,
        defaults={"doc_type": doc_type, "text": text},
    )
    if created:
        # Appearing on every request = the extraction needs adjusting.
        logger.info(
            "New legal text snapshot for %s (%s)", doc_type, text_hash)
    return text_hash


def fetch_legal_text(doc_type):
    url = settings.LEGAL_TEXT_URLS[doc_type]
    try:
        response = requests.get(url, timeout=FETCH_TIMEOUT)
        response.raise_for_status()
    except requests.RequestException as e:
        raise LegalTextError(f"Could not fetch {doc_type}: {e}") from e

    response.encoding = "utf-8"
    text = extract_text(response.text, strip_stand=True)
    if len(text) < MIN_TEXT_LENGTH:
        raise LegalTextError(
            f"Fetched text for {doc_type} is too short ({len(text)} chars)")
    return text


def fetch_current_hashes():
    """Fetches the IT-Recht texts, snapshots them, returns their hashes."""
    return {
        doc_type: snapshot_text(doc_type, fetch_legal_text(doc_type))
        for doc_type in EXTERNAL_DOCS
    }


def local_doc_hash(doc_type):
    """Hash of one of our own documents (see LOCAL_DOCS)."""
    template_name = LOCAL_DOCS[doc_type]
    try:
        source = get_template(template_name).template.source
    except TemplateDoesNotExist as e:
        raise LegalTextError(f"Template {template_name} not found") from e
    return snapshot_text(doc_type, extract_text(source))


def avv_hash():
    return local_doc_hash("avv")


def b2b_hash():
    """Hash of the B2B checkbox text in the active language."""
    return snapshot_text("b2b", normalize_text(str(B2B_TEXT)))


def make_legal_token(hashes):
    return signing.dumps(hashes, salt=TOKEN_SALT)


def read_legal_token(token):
    try:
        data = signing.loads(token, salt=TOKEN_SALT, max_age=TOKEN_MAX_AGE)
    except signing.BadSignature as e:  # includes SignatureExpired
        raise LegalTextError(f"Invalid or expired legal token: {e}") from e
    if not isinstance(data, dict) or not all(k in data for k in EXTERNAL_DOCS):
        raise LegalTextError("Legal token has unexpected content")
    return data


def resolve_consent_hashes(token, doc_types):
    """
    Returns {doc_type: hash} for the documents being consented to.
    agb/gdpr come from the signed token (what the page showed),
    our own documents (LOCAL_DOCS) and b2b are hashed from our own files.
    """
    signed = read_legal_token(token)
    hashes = {}
    for doc_type in doc_types:
        if doc_type in EXTERNAL_DOCS:
            hashes[doc_type] = signed[doc_type]
        elif doc_type in LOCAL_DOCS:
            hashes[doc_type] = local_doc_hash(doc_type)
        elif doc_type == "b2b":
            hashes[doc_type] = b2b_hash()
        else:
            raise LegalTextError(f"Unknown document type: {doc_type}")
    return hashes
