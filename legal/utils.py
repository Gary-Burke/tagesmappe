# legal/utils.py
import hashlib
import logging
import re
from html.parser import HTMLParser

from django.template import TemplateDoesNotExist
from django.template.loader import get_template
from django.utils.translation import gettext_lazy

from .models import LegalTextSnapshot

logger = logging.getLogger(__name__)

# The documents an owner consents to. The template source is the text that
# gets hashed, so keep these templates free of template tags and variables.
# agb and gdpr hold the HTML from IT-Recht Kanzlei unchanged (its "Stand:"
# line dates the version); gdpr adds our own supplement after it. Bump the
# version line of our own texts whenever their wording changes.
LOCAL_DOCS = {
    "agb": "legal/agb_text.html",
    "gdpr": "legal/gdpr_text.html",
    "avv": "legal/avv_text.html",
}

# Where each consented document can be found; stored with each
# ConsentRecord.
DOCUMENT_URLS = {
    'agb': 'www.tagesmappe.de/agb/',
    'gdpr': 'www.tagesmappe.de/privacy-policy/',
    'avv': 'www.tagesmappe.de/avv/',
    'b2b': 'www.tagesmappe.de/profiles/onboarding/',
}

# Single source for the B2B checkbox text: the onboarding template renders
# it and b2b_hash() hashes it. Keep the msgid identical to the existing
# translation entry so the English version keeps working.
B2B_TEXT = gettext_lazy(
    "Ich erkläre, dass ich diese Software ausschließlich für gewerbliche oder "
    "selbstständige berufliche Zwecke (B2B) erwerbe.*"
)


class LegalTextError(Exception):
    """A legal text could not be read or verified."""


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


def extract_text(html):
    """Visible text of the HTML. HTML comments are not part of it."""
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    return normalize_text("".join(parser.parts))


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


def local_doc_hash(doc_type):
    """Hash of one of the documents in LOCAL_DOCS."""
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


def resolve_consent_hashes(doc_types):
    """
    Returns {doc_type: hash} for the documents being consented to:
    LOCAL_DOCS are hashed from their templates, b2b from B2B_TEXT.
    """
    hashes = {}
    for doc_type in doc_types:
        if doc_type in LOCAL_DOCS:
            hashes[doc_type] = local_doc_hash(doc_type)
        elif doc_type == "b2b":
            hashes[doc_type] = b2b_hash()
        else:
            raise LegalTextError(f"Unknown document type: {doc_type}")
    return hashes
