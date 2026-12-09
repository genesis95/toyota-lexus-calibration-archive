#!/usr/bin/env python3
"""Offline parser and codec for Toyota CUW calibration containers.
"""
from __future__ import annotations

import argparse
import re
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

from toyota_gen2 import (
    decompress_native_write_block,
    encode_native_write_stream,
    inverse_transform_native_write_block,
)

_MAGIC = b"\x00CALIBRATION\x00"
_VERSION = 4
_FIXED_NAME = "attach.att"
_HEADER_SIZE = 42
_FILE_CRC_OFFSET = 0x12
_HEX_LINE_BYTES = 16


def _u16(data: bytes) -> int:
    return int.from_bytes(data, "big")


def _u32(data: bytes) -> int:
    return int.from_bytes(data, "big")


def _crc32(data: bytes) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


@dataclass
class CUWAttachment:
    name: str
    payload: bytes


@dataclass
class CUWFile:
    metadata: bytes
    attachments: list[CUWAttachment]
    version: int = _VERSION

    @property
    def metadata_text(self) -> str:
        """Return the INI-like metadata preceding the attachment-count byte."""
        return self.metadata.decode("ascii")


@dataclass
class NativeRecord:
    kind: int
    original_len: int
    payload: bytes

    @property
    def compressed_len(self) -> int | None:
        return len(self.payload) if self.kind == 1 else None

    def encode(self) -> bytes:
        if self.kind == 0:
            if len(self.payload) != self.original_len:
                raise ValueError("raw record length mismatch")
            return b"\x5A\x56\x00" + struct.pack(">H", self.original_len) + self.payload
        if self.kind == 1:
            return (
                b"\x5A\x56\x01"
                + struct.pack(">HH", len(self.payload), self.original_len)
                + self.payload
            )
        raise ValueError("unsupported native record kind")


def parse_cuw(data: bytes) -> CUWFile:
    """Parse and fully validate a CUW container, including every CRC32."""
    if len(data) < _HEADER_SIZE or not data.startswith(_MAGIC):
        raise ValueError("not a supported CUW container")
    version = data[13]
    if version != _VERSION:
        raise ValueError(f"unsupported CUW version {version}")
    if _u32(data[14:18]) != _crc32(data[_FILE_CRC_OFFSET:]):
        raise ValueError("CUW top-level CRC32 mismatch")
    if _u32(data[18:22]) != len(data):
        raise ValueError("CUW declared file size mismatch")

    name_len = _u16(data[22:24])
    if name_len != len(_FIXED_NAME) or data[24:24 + name_len] != _FIXED_NAME.encode():
        raise ValueError("unexpected CUW metadata attachment name")
    metadata_len = _u32(data[34:38])
    metadata_crc = _u32(data[38:42])
    metadata_end = _HEADER_SIZE + metadata_len
    if metadata_len < 1 or metadata_end > len(data):
        raise ValueError("invalid CUW metadata length")
    metadata = data[_HEADER_SIZE:metadata_end]
    if _crc32(metadata) != metadata_crc:
        raise ValueError("CUW metadata CRC32 mismatch")

    if metadata_end >= len(data):
        raise ValueError("missing CUW attachment count")
    attachment_count = data[metadata_end]
    attachments: list[CUWAttachment] = []
    position = metadata_end + 1
    for _ in range(attachment_count):
        if position + 2 > len(data):
            raise ValueError("truncated CUW attachment descriptor")
        name_length = _u16(data[position:position + 2])
        position += 2
        if not name_length or position + name_length + 8 > len(data):
            raise ValueError("invalid CUW attachment name length")
        raw_name = data[position:position + name_length]
        position += name_length
        try:
            name = raw_name.decode("ascii")
        except UnicodeDecodeError as exc:
            raise ValueError("non-ASCII CUW attachment name") from exc
        payload_len = _u32(data[position:position + 4])
        payload_crc = _u32(data[position + 4:position + 8])
        position += 8
        if position + payload_len > len(data):
            raise ValueError("truncated CUW attachment payload")
        payload = data[position:position + payload_len]
        position += payload_len
        if _crc32(payload) != payload_crc:
            raise ValueError(f"CUW attachment CRC32 mismatch: {name}")
        attachments.append(CUWAttachment(name, payload))
    if position != len(data):
        raise ValueError("unexpected trailing bytes after CUW attachments")
    return CUWFile(metadata, attachments, version)


def build_cuw(container: CUWFile) -> bytes:
    """Rebuild a CUW, recalculating all lengths and CRC32 values."""
    if container.version != _VERSION:
        raise ValueError("unsupported CUW version")
    if not container.metadata or len(container.attachments) > 0xFF:
        raise ValueError("invalid CUW metadata or attachment count")
    metadata = container.metadata
    fixed_name = _FIXED_NAME.encode("ascii")
    body = bytearray(struct.pack(">H", len(fixed_name)))
    body.extend(fixed_name)
    body.extend(struct.pack(">II", len(metadata), _crc32(metadata)))
    body.extend(metadata)
    body.append(len(container.attachments))
    for attachment in container.attachments:
        name = attachment.name.encode("ascii")
        if not 1 <= len(name) <= 0xFFFF:
            raise ValueError("invalid attachment name length")
        body.extend(struct.pack(">H", len(name)))
        body.extend(name)
        body.extend(struct.pack(">II", len(attachment.payload), _crc32(attachment.payload)))
        body.extend(attachment.payload)
    file_size = _FILE_CRC_OFFSET + 4 + len(body)
    if file_size > 0xFFFFFFFF:
        raise ValueError("CUW is too large")
    size_and_body = struct.pack(">I", file_size) + body
    header = _MAGIC + bytes([container.version])
    header += struct.pack(">I", _crc32(size_and_body))
    return header + size_and_body


def decode_hex_payload(payload: bytes) -> bytes:
    """Decode an attachment's whitespace-separated uppercase ASCII-hex stream."""
    compact = re.sub(rb"[\x09\x0A\x0D\x20]+", b"", payload)
    if not compact or len(compact) % 2 or re.search(rb"[^0-9A-Fa-f]", compact):
        raise ValueError("attachment is not a complete ASCII-hex payload")
    try:
        return bytes.fromhex(compact.decode("ascii"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError("invalid ASCII-hex attachment") from exc


def encode_hex_payload(data: bytes) -> bytes:
    """Emit canonical 16-byte (32-character) uppercase hex lines with CRLF."""
    text = data.hex().upper()
    return b"".join(
        text[offset:offset + _HEX_LINE_BYTES * 2].encode("ascii") + b"\r\n"
        for offset in range(0, len(text), _HEX_LINE_BYTES * 2)
    )


def parse_native_records(data: bytes) -> list[NativeRecord]:
    """Parse concatenated per-block 5A56 records without a terminator."""
    records: list[NativeRecord] = []
    position = 0
    while position < len(data):
        if position + 5 > len(data) or data[position:position + 2] != b"\x5A\x56":
            raise ValueError(f"invalid native record magic at offset 0x{position:X}")
        kind = data[position + 2]
        if kind == 0:
            original_len = _u16(data[position + 3:position + 5])
            header = 5
            payload_len = original_len
        elif kind == 1:
            if position + 7 > len(data):
                raise ValueError("truncated compressed native record header")
            payload_len = _u16(data[position + 3:position + 5])
            original_len = _u16(data[position + 5:position + 7])
            header = 7
        else:
            raise ValueError(f"unsupported native record kind {kind} at 0x{position:X}")
        end = position + header + payload_len
        if end > len(data):
            raise ValueError("truncated native record payload")
        records.append(NativeRecord(kind, original_len, data[position + header:end]))
        position = end
    return records


def decode_native_records(records: list[NativeRecord]) -> bytes:
    """Decompress records and invert substitution to recover a plaintext image."""
    if not records:
        raise ValueError("native image contains no records")
    transformed_blocks: list[bytes] = []
    for index, record in enumerate(records):
        if record.original_len != 0x1000:
            raise ValueError(f"record {index} is not a complete 4 KiB block")
        if record.kind == 0:
            transformed = record.payload
        else:
            transformed = decompress_native_write_block(record.payload, record.original_len)
        transformed_blocks.append(transformed)
    count = len(transformed_blocks)
    return b"".join(
        inverse_transform_native_write_block(block, index, count)
        for index, block in enumerate(transformed_blocks)
    )


def decode_image_payload(payload: bytes) -> bytes:
    """Decode one CUW ASCII-hex attachment to a plaintext firmware image."""
    return decode_native_records(parse_native_records(decode_hex_payload(payload)))


def encode_image_payload(image: bytes) -> bytes:
    """Encode a complete plaintext image into canonical CUW attachment form.

    Unlike the low-level application loop, this safe wrapper rejects trailing
    partial blocks rather than silently ignoring them. Compression choices can
    differ from another producer, but decoding the result returns ``image``.
    """
    if not image or len(image) % 0x1000:
        raise ValueError("plaintext image size must be a nonzero multiple of 4096")
    return b"".join(
        encode_hex_payload(record) for record in encode_native_write_stream(image)
    )


def inspect(container: CUWFile) -> str:
    lines = [
        f"CUW version: {container.version}",
        f"Metadata bytes: {len(container.metadata)}",
        f"Attachments: {len(container.attachments)}",
    ]
    for index, attachment in enumerate(container.attachments, 1):
        records = parse_native_records(decode_hex_payload(attachment.payload))
        original_size = sum(record.original_len for record in records)
        compressed = sum(record.kind == 1 for record in records)
        lines.append(
            f"  {index}: {attachment.name}; payload={len(attachment.payload)} bytes; "
            f"records={len(records)}; image={original_size} bytes; "
            f"compressed={compressed}; raw={len(records) - compressed}"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("inspect", "decode", "reencode"):
        sub = subparsers.add_parser(name)
        sub.add_argument("input", type=Path)
        if name == "decode":
            sub.add_argument("output_dir", type=Path)
        if name == "reencode":
            sub.add_argument("output", type=Path)
            sub.add_argument(
                "--attachment", action="append", default=[], metavar="INDEX=BIN",
                help="replace a 1-based attachment with a plaintext image",
            )
    args = parser.parse_args()
    container = parse_cuw(args.input.read_bytes())
    if args.command == "inspect":
        print(inspect(container))
        return
    if args.command == "decode":
        args.output_dir.mkdir(parents=True, exist_ok=True)
        for index, attachment in enumerate(container.attachments, 1):
            image = decode_image_payload(attachment.payload)
            output = args.output_dir / f"{index:02d}-{Path(attachment.name).name}.bin"
            output.write_bytes(image)
            print(f"{output}: {len(image)} bytes")
        return

    replacements: dict[int, bytes] = {}
    for specification in args.attachment:
        index_text, separator, path_text = specification.partition("=")
        if not separator:
            parser.error("--attachment requires INDEX=BIN")
        index = int(index_text, 10)
        if not 1 <= index <= len(container.attachments):
            parser.error(f"attachment index must be 1..{len(container.attachments)}")
        replacements[index - 1] = Path(path_text).read_bytes()
    for index, image in replacements.items():
        container.attachments[index].payload = encode_image_payload(image)
    args.output.write_bytes(build_cuw(container))
    print(f"{args.output}: {args.output.stat().st_size} bytes")


if __name__ == "__main__":
    main()
