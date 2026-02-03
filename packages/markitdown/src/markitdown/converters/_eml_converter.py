import sys
import email
import re
from email import policy
from email.message import EmailMessage
from typing import Any, BinaryIO
from bs4 import BeautifulSoup
from .._stream_info import StreamInfo
from .._base_converter import DocumentConverter, DocumentConverterResult

ACCEPTED_MIME_TYPE_PREFIXES = [
    "message/rfc822",
]

ACCEPTED_FILE_EXTENSIONS = [".eml"]


class EmlConverter(DocumentConverter):
    """Converts .eml (email) files to markdown by extracting email metadata and content.

    Uses Python's built-in email package to parse the .eml file structure and extract:
    - Email headers (From, To, Subject, Date, etc.)
    - Email body content (plain text and HTML)
    """

    def accepts(
        self,
        file_stream: BinaryIO,
        stream_info: StreamInfo,
        **kwargs: Any,
    ) -> bool:
        mimetype = (stream_info.mimetype or "").lower()
        extension = (stream_info.extension or "").lower()

        # Check the extension and mimetype
        if extension in ACCEPTED_FILE_EXTENSIONS:
            return True

        for prefix in ACCEPTED_MIME_TYPE_PREFIXES:
            if mimetype.startswith(prefix):
                return True

        return False

    def convert(
        self,
        file_stream: BinaryIO,
        stream_info: StreamInfo,
        **kwargs: Any,
    ) -> DocumentConverterResult:
        # Read the email content
        email_bytes = file_stream.read()

        # Parse the email using the default policy
        msg = email.message_from_bytes(email_bytes, policy=policy.default)

        # Get important headers
        subject = msg.get("Subject")
        from_header = msg.get("From")
        to_header = msg.get("To")
        cc_header = msg.get("Cc")
        date_header = msg.get("Date")

        # Start with subject as the main header
        md_content = ""
        if subject:
            md_content = f"# {subject}\n\n"
        else:
            md_content = "# Email\n\n"

        # Add metadata with bold labels
        if from_header:
            md_content += f"**From:** {from_header}\n\n"
        if to_header:
            md_content += f"**To:** {to_header}\n\n"
        if cc_header:
            md_content += f"**Cc:** {cc_header}\n\n"
        if date_header:
            md_content += f"**Date:** {date_header}\n\n"

        # Add a separator before content
        md_content += "---\n\n"

        # Get email body
        body = self._extract_body(msg)
        if body:
            md_content += body

        return DocumentConverterResult(
            markdown=md_content.strip(),
            title=subject,
        )

    def _extract_body(self, msg: EmailMessage) -> str:
        """Extract the email body, preferring plain text over HTML."""
        body = ""

        # Try to get plain text body first
        if msg.is_multipart():
            for part in msg.walk():
                content_type = part.get_content_type()
                content_disposition = str(part.get("Content-Disposition", ""))

                # Skip attachments
                if "attachment" in content_disposition:
                    continue

                # Get plain text
                if content_type == "text/plain":
                    try:
                        body = part.get_content()
                        break
                    except Exception:
                        try:
                            body = part.get_payload(decode=True).decode("utf-8", errors="ignore")
                            break
                        except Exception:
                            continue

            # If no plain text found, try HTML
            if not body:
                for part in msg.walk():
                    content_type = part.get_content_type()
                    content_disposition = str(part.get("Content-Disposition", ""))

                    # Skip attachments
                    if "attachment" in content_disposition:
                        continue

                    if content_type == "text/html":
                        try:
                            html_content = part.get_content()
                            body = self._html_to_clean_text(html_content)
                            break
                        except Exception:
                            try:
                                html_bytes = part.get_payload(decode=True)
                                html_content = html_bytes.decode("utf-8", errors="ignore")
                                body = self._html_to_clean_text(html_content)
                                break
                            except Exception:
                                continue
        else:
            # Not multipart, just get the body
            content_type = msg.get_content_type()

            try:
                content = msg.get_content()

                # If it's HTML, convert to text
                if content_type == "text/html":
                    body = self._html_to_clean_text(content)
                else:
                    body = content
            except Exception:
                try:
                    payload = msg.get_payload(decode=True)
                    content = payload.decode("utf-8", errors="ignore")

                    # If it's HTML, convert to text
                    if content_type == "text/html":
                        body = self._html_to_clean_text(content)
                    else:
                        body = content
                except Exception:
                    body = ""

        return self._clean_text(body)

    def _html_to_clean_text(self, html_content: str) -> str:
        """Convert HTML to clean text, removing styles and scripts but preserving content."""
        soup = BeautifulSoup(html_content, "html.parser")

        # Remove script, style, and other non-content elements
        for element in soup(["script", "style", "meta", "link", "noscript"]):
            element.decompose()

        # Process links with images (clickable images)
        # Must be done before processing standalone images
        for link in soup.find_all("a"):
            href = link.get("href", "")

            # Check if the link contains an image
            img = link.find("img")
            if img and href:
                alt_text = img.get("alt", "")
                src = img.get("src", "")
                if src:
                    # Create markdown for clickable image: [![alt](image_url)](link_url)
                    img_markdown = f"[![{alt_text}]({src})]({href})"
                    link.replace_with(soup.new_string(img_markdown + "\n"))
                else:
                    # Image without src, just use link text
                    link_text = link.get_text(strip=True)
                    if link_text:
                        link.replace_with(soup.new_string(f"[{link_text}]({href})"))
            elif href:
                # Regular text link
                link_text = link.get_text(strip=True)
                if link_text:
                    link.replace_with(soup.new_string(f"[{link_text}]({href})"))

        # Process remaining standalone images (not inside links)
        for img in soup.find_all("img"):
            alt_text = img.get("alt", "")
            src = img.get("src", "")
            if src:
                # Create proper markdown image syntax: ![alt](url)
                img_markdown = f"![{alt_text}]({src})"
                img.replace_with(soup.new_string(img_markdown + "\n"))
            elif alt_text:
                # No src but has alt text
                img_text = f"[Image: {alt_text}]"
                img.replace_with(soup.new_string(img_text + "\n"))

        # Get text with newline separators
        text = soup.get_text(separator="\n")
        return text

    def _clean_text(self, text: str) -> str:
        """Clean up text by removing problematic characters and excess whitespace."""
        # Remove zero-width characters and other problematic Unicode characters
        # \u200b = zero-width space
        # \u200c = zero-width non-joiner
        # \u200d = zero-width joiner
        # \ufeff = zero-width no-break space (BOM)
        # \u00ad = soft hyphen
        # \u034f = combining grapheme joiner
        # \u180e = mongolian vowel separator
        text = re.sub(r'[\u200b\u200c\u200d\ufeff\u00ad\u034f\u180e\u2060\u2061\u2062\u2063\u2064\u206a-\u206f]', '', text)

        # Remove other invisible/control characters (except standard whitespace)
        text = re.sub(r'[\u0000-\u0008\u000b-\u000c\u000e-\u001f\u007f-\u009f]', '', text)

        # Replace multiple consecutive newlines with at most 2
        text = re.sub(r'\n{3,}', '\n\n', text)

        # Remove lines that are just whitespace
        lines = [line.rstrip() for line in text.split('\n')]

        # Remove excessive empty lines
        cleaned_lines = []
        prev_empty = False
        for line in lines:
            if line.strip():
                cleaned_lines.append(line)
                prev_empty = False
            elif not prev_empty:
                cleaned_lines.append('')
                prev_empty = True

        return '\n'.join(cleaned_lines).strip()
