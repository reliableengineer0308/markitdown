import sys
import struct
from datetime import datetime, timezone
from typing import Any, List, Union, BinaryIO
from .._stream_info import StreamInfo
from .._base_converter import DocumentConverter, DocumentConverterResult
from .._exceptions import MissingDependencyException, MISSING_DEPENDENCY_MESSAGE

# Try loading optional (but in this case, required) dependencies
# Save reporting of any exceptions for later
_dependency_exc_info = None
olefile = None
try:
    import olefile  # type: ignore[no-redef]
except ImportError:
    # Preserve the error and stack trace for later
    _dependency_exc_info = sys.exc_info()

ACCEPTED_MIME_TYPE_PREFIXES = [
    "application/vnd.ms-outlook",
]

ACCEPTED_FILE_EXTENSIONS = [".msg"]


class OutlookMsgConverter(DocumentConverter):
    """Converts Outlook .msg files to markdown by extracting email metadata and content.

    Uses the olefile package to parse the .msg file structure and extract:
    - Email headers (From, To, CC, BCC, Subject, Date Sent)
    - Email body content
    - Attachment names
    """

    def accepts(
        self,
        file_stream: BinaryIO,
        stream_info: StreamInfo,
        **kwargs: Any,  # Options to pass to the converter
    ) -> bool:
        mimetype = (stream_info.mimetype or "").lower()
        extension = (stream_info.extension or "").lower()

        # Check the extension and mimetype
        if extension in ACCEPTED_FILE_EXTENSIONS:
            return True

        for prefix in ACCEPTED_MIME_TYPE_PREFIXES:
            if mimetype.startswith(prefix):
                return True

        # Brute force, check if we have an OLE file
        cur_pos = file_stream.tell()
        try:
            if olefile and not olefile.isOleFile(file_stream):
                return False
        finally:
            file_stream.seek(cur_pos)

        # Brue force, check if it's an Outlook file
        try:
            if olefile is not None:
                msg = olefile.OleFileIO(file_stream)
                toc = "\n".join([str(stream) for stream in msg.listdir()])
                return (
                    "__properties_version1.0" in toc
                    and "__recip_version1.0_#00000000" in toc
                )
        except Exception as e:
            pass
        finally:
            file_stream.seek(cur_pos)

        return False

    def convert(
        self,
        file_stream: BinaryIO,
        stream_info: StreamInfo,
        **kwargs: Any,  # Options to pass to the converter
    ) -> DocumentConverterResult:
        # Check: the dependencies
        if _dependency_exc_info is not None:
            raise MissingDependencyException(
                MISSING_DEPENDENCY_MESSAGE.format(
                    converter=type(self).__name__,
                    extension=".msg",
                    feature="outlook",
                )
            ) from _dependency_exc_info[
                1
            ].with_traceback(  # type: ignore[union-attr]
                _dependency_exc_info[2]
            )

        assert (
            olefile is not None
        )  # If we made it this far, olefile should be available
        msg = olefile.OleFileIO(file_stream)

        # Extract email metadata
        md_content = "# Email Message\n\n"

        # Get headers (ordered for output)
        headers = [
            ("From", self._get_stream_data(msg, "__substg1.0_0C1F001F")),
            ("To", self._get_stream_data(msg, "__substg1.0_0E04001F")),
            ("CC", self._get_stream_data(msg, "__substg1.0_0E0E001F")),
            ("BCC", self._get_stream_data(msg, "__substg1.0_0E0F001F")),
            ("Subject", self._get_stream_data(msg, "__substg1.0_0037001F")),
            ("Date Sent", self._get_date_sent(msg)),
        ]

        subject = None
        for key, value in headers:
            if value:
                md_content += f"**{key}:** {value}\n"
            if key == "Subject":
                subject = value

        # Get attachments
        attachments = self._get_attachments(msg)
        if attachments:
            md_content += "\n**Attachments:**\n"
            for name in attachments:
                md_content += f"- {name}\n"

        md_content += "\n## Content\n\n"

        # Get email body
        body = self._get_stream_data(msg, "__substg1.0_1000001F")
        if body:
            md_content += body

        msg.close()

        return DocumentConverterResult(
            markdown=md_content.strip(),
            title=subject,
        )

    def _get_stream_data(self, msg: Any, stream_path: str) -> Union[str, None]:
        """Helper to safely extract and decode stream data from the MSG file."""
        assert olefile is not None
        assert isinstance(
            msg, olefile.OleFileIO
        )  # Ensure msg is of the correct type (type hinting is not possible with the optional olefile package)

        try:
            if msg.exists(stream_path):
                data = msg.openstream(stream_path).read()
                # Try UTF-16 first (common for .msg files)
                try:
                    return data.decode("utf-16-le").strip()
                except UnicodeDecodeError:
                    # Fall back to UTF-8
                    try:
                        return data.decode("utf-8").strip()
                    except UnicodeDecodeError:
                        # Last resort - ignore errors
                        return data.decode("utf-8", errors="ignore").strip()
        except Exception:
            pass
        return None

    def _get_date_sent(self, msg: Any) -> Union[str, None]:
        """Extract the Date Sent (property 0x0039, PT_SYSTIME) from the root properties blob.

        PT_SYSTIME values are stored inline as 8-byte Windows FILETIME values
        in the __properties_version1.0 stream, not as separate substg streams.

        Per MS-OXMSG each 16-byte property entry is laid out as:
            bytes 0-1: prop_type  (uint16 LE)
            bytes 2-3: prop_id    (uint16 LE)
            bytes 4-7: flags      (uint32 LE)
            bytes 8-15: value     (uint64 LE)

        The root message properties stream has a 32-byte header; sub-storage
        streams (attachments/recipients) use an 8-byte header.  This method
        only reads the root stream, so it starts scanning at offset 32.
        """
        assert olefile is not None
        # 100-nanosecond intervals between 1601-01-01 (Windows epoch) and 1970-01-01 (Unix epoch)
        EPOCH_DIFF = 116444736000000000
        try:
            if not msg.exists("__properties_version1.0"):
                return None
            data = msg.openstream("__properties_version1.0").read()
            # Root properties header is 32 bytes; property entries follow
            for offset in range(32, len(data) - 15, 16):
                prop_type = struct.unpack_from("<H", data, offset)[0]
                prop_id = struct.unpack_from("<H", data, offset + 2)[0]
                if prop_id == 0x0039 and prop_type == 0x0040:  # PidTagMessageDate, PT_SYSTIME
                    filetime = struct.unpack_from("<Q", data, offset + 8)[0]
                    unix_ts = (filetime - EPOCH_DIFF) / 10_000_000.0
                    dt = datetime.fromtimestamp(unix_ts, tz=timezone.utc)
                    return dt.strftime("%Y-%m-%d %H:%M:%S UTC")
        except Exception:
            pass
        return None

    def _get_attachments(self, msg: Any) -> List[str]:
        """Extract attachment filenames from __attach_version1.0_#XXXXXXXX sub-storages."""
        assert olefile is not None
        attachments = []
        try:
            for entry in msg.listdir():
                # Attachment storages contain the long filename at __substg1.0_3704001F
                if len(entry) == 2 and entry[0].startswith("__attach_version1.0_") and entry[1] == "__substg1.0_3704001F":
                    stream_path = "/".join(entry)
                    name = self._get_stream_data(msg, stream_path)
                    if name:
                        attachments.append(name)
        except Exception:
            pass
        return attachments
