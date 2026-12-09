#!/usr/bin/env python3

from __future__ import annotations

from collections.abc import Iterable

GEN2_READ_PREFIX = bytes.fromhex("23 15 01")
GEN2_BLOCK_SIZE = 0xFA
GEN2_SIGNATURE_SIZE = 0x24
GEN2_SIGNATURE_ADDRESSES = (0x1000, 0x13FFDC, 0x17FFDC, 0x1FFFDC)
GEN2_IMAGE_SIZES = (0x140000, 0x180000, 0x200000)


def with_can_id(can_id: int, payload: bytes) -> bytes:
    """Prefix an application payload with the four-byte big-endian CAN ID."""
    if not 0 <= can_id <= 0x1FFFFFFF:
        raise ValueError("CAN ID must fit in 29 bits")
    return can_id.to_bytes(4, "big") + payload


def build_read_request(address: int, length: int, *, can_id: int = 0x700) -> bytes:
    """Build the Gen2 read request used by the strict read loop.

    The four address bytes and one length byte follow service bytes 23 15 01.
    """
    if not 0 <= address <= 0xFFFFFFFF:
        raise ValueError("address must fit in 32 bits")
    if not 1 <= length <= 0xFF:
        raise ValueError("length must be between 1 and 255 bytes")
    payload = GEN2_READ_PREFIX + address.to_bytes(4, "big") + bytes([length])
    return with_can_id(can_id, payload)


def signature_requests() -> list[bytes]:
    """Return the four 36-byte probes used to infer the physical image size."""
    return [build_read_request(address, GEN2_SIGNATURE_SIZE) for address in GEN2_SIGNATURE_ADDRESSES]


def _equal_count(left: bytes, right: bytes) -> int:
    if len(left) != GEN2_SIGNATURE_SIZE or len(right) != GEN2_SIGNATURE_SIZE:
        raise ValueError("signature buffers must each contain exactly 36 bytes")
    return sum(a == b for a, b in zip(left, right, strict=True))


def infer_image_size(reference: bytes, at_13ffdc: bytes, at_17ffdc: bytes, at_1fffdc: bytes) -> int:
    """Reproduce the application's mirrored-signature size selection.

    Ties retain the application's priority: 1.25 MiB, then 1.5 MiB, then 2 MiB.
    """
    counts = (
        _equal_count(reference, at_13ffdc),
        _equal_count(reference, at_17ffdc),
        _equal_count(reference, at_1fffdc),
    )
    if counts[0] >= counts[1] and counts[0] >= counts[2]:
        return GEN2_IMAGE_SIZES[0]
    if counts[1] >= counts[0] and counts[1] >= counts[2]:
        return GEN2_IMAGE_SIZES[1]
    return GEN2_IMAGE_SIZES[2]


def read_blocks(image_size: int, *, start: int = 0x1000) -> list[tuple[int, int]]:
    """Return (address, length) pairs for the strict Gen2 block-read loop."""
    if image_size not in GEN2_IMAGE_SIZES:
        raise ValueError("unsupported Gen2 image size")
    if not 0 <= start < image_size:
        raise ValueError("start must be inside the image")
    blocks = []
    address = start
    while address < image_size:
        length = min(GEN2_BLOCK_SIZE, image_size - address)
        blocks.append((address, length))
        address += length
    return blocks


def transform_p5_seed_response(response: bytes | bytearray) -> bytes:
    """Transform a received P5 67 01 buffer into the application's 27 02 buffer.

    The input includes the four-byte CAN identifier. The routine preserves the
    CAN ID and response[6], replaces response[4:6] with 27 02, and XORs
    response[7] and response[8] with 60. Both inspected P5 unlock exchanges use
    this same transformation. No positive-response validation is added here
    because the recovered application path did not perform it at these sites.
    """
    if len(response) < 9:
        raise ValueError("P5 seed response buffer must contain at least nine bytes")
    result = bytearray(response)
    result[4] = 0x27
    result[5] = 0x02
    result[7] ^= 0x60
    result[8] ^= 0x60
    return bytes(result)


def parse_positive_read_payload(response: bytes, requested_length: int) -> bytes:
    """Extract a Gen2 read payload using the application's buffer layout."""
    if not 1 <= requested_length <= 0xFF:
        raise ValueError("requested length must be between 1 and 255 bytes")
    if len(response) < 5 + requested_length:
        raise ValueError("response is shorter than the requested payload")
    if response[4] != 0x63:
        raise ValueError("response does not contain positive service 63")
    return response[5:5 + requested_length]


def block_requests(image_size: int) -> list[bytes]:
    """Build every strict-loop request for an inferred image size."""
    return [build_read_request(address, length) for address, length in read_blocks(image_size)]


# Substitution tables at 0x0249E2C4, 0x0249E3C4, 0x0249E4C4, and
# 0x0249E5C4 in the analyzed dump. Each is a permutation of 0..255.
_WRITE_TABLES = tuple(bytes.fromhex(value) for value in (
    "e0dfb940a94110e29798f3c9205ad40729ae0ef7fe68d8157f8a2a7069256f491fa36a5550044c3bb3c42f6212fd5d1833449afc9d6358ca22b2b89b80fadaee4accf21defcd2354dcab0b0dfbf432c02b5c77c5b5359505264d926ca52181851ce79c569f271e177566ddff362eaf9619f6d6d0d567e95f7887a0a7c1b6881acf79be52a1b73f538e93d7b01bde7e91bb013831376d6bf189908f575bd9006043d30ce36113adba24f0827a7bc751cbe48d2d3a59b4837d0a3999acd2f5e8842c5eeaa6457cc2e54b4fed86ec0334a442658b0914943ddb0674728c73ebbdaa6ef8c3b1a80fe1084e3ccec8d1c676bf166430283e46e6f9711147bc4802a29e",
    "213e87012052d8cec02fe0f76146addfa04b81cb601850a9b1f278fa99e141280bac4230b23282126af13b45a62202067ca3e5978b2c8c2a68ea6403fd9b253a74132dabba240f7df565ef1cd74d6d597a4fc5daa8b5f4931bbc0753ddd298e4b9b00e198f92493f9d27f83de86e4ea258b7179ec68e3547cfd0eeb4ed77408333c17f679189de3196f6eb00d51f29758436d9af665fff88799ff96ba13856119a1d346ca5dbd1231a5c43c30c2e95e27be95d71c22b1562ccc8ca51bb4463f30572bfd3bd1ebefb7ee3c45ab3aa0a8d9404a45b54e60d8aa773cd5580fc4cd6863cb66f4a7076ecc7ae1008fedc37575e488509f02614b8d439e790699c16c9",
    "03bfb9b34c986af289ab4532fb6b645b7182c4d1bd3aec80658cb2c5dc11953b49cf87eb773156ba63369679662bafd823916808c1f8372f4f851319c3e950d926a0a654fe07394e7b5986900960c0b7ced6b16e0c9e4058ea20764af999d43f0d142aad44b6622e84bb5ccc33f7050ed5a37cfcf341aa2d5522cb939ae48e1c978a0bacb570fa15e21da71b2443386cdb7542302c8b941272e806525acae3d0e1a9780a8867f12848d2bc7feff04b81b05d1600e68f6146d701216da218c702bec6171e3dee3547275ff66f749ff4deff10dfc83e2992e07e51b85e1f9de7a157259b3cc2a41af5839cdaa8b4d373e5edc969cdaea57a04fd7ddd4d53340f8d",
    "331146d8414788ff01a52b21d320c9597f08894426f973861874beb1bffb80f703b5feb3e5625c45ce2202045114dbf109bbfae2ebf2b44bac6f818b8248f33c0b0c132ce3c17a0d6d7b524da2343ecc2dc4658d9406dd9ebc558cf4ed274ca76e3a9a4ed779969dee7ede5e2edce790ef981684c61977916bd94f40d6b01067d217d172833f391ef6e15f5638a6120f70ea6cc0a1695b9f6176a8da58b768f8cbab92e0fce43bc24ad0b69c8a53ba00e8541c1ab9f532a42a3595a01b7c28c55db275fd9b43addf49d523e9ec07caaa8705a3857d6ad4cd93250a7864c3635a2faf60e68ea9423050c87166cfbd37990e29c7ae1d3115971f8fb8573d3624f0",
))
_WRITE_BLOCK_SIZE = 0x1000


def _hash3(data: bytes, offset: int) -> int:
    value = (data[offset] << 16) | (data[offset + 1] << 8) | data[offset + 2]
    return ((value >> 8) - value * 5) & 0xFFFF


def compress_native_write_block(data: bytes, output_capacity: int | None = None) -> bytes:
    """Reproduce the LZ encoder at 0x0123FBB0.

    An empty result means that compression failed or did not fit the caller's
    output bound. The application then emits an uncompressed 5A56 record.
    """
    if output_capacity is None:
        output_capacity = len(data) - 4 if len(data) > 4 else len(data)
    if not data or output_capacity <= 0:
        return b""

    history: list[int | None] = [None] * 0x10000
    output = bytearray([0])  # Reserve the first literal-run control byte.
    literal_count = 0
    source = 0

    def finish_literal_run(*, reserve_next: bool = False) -> None:
        nonlocal literal_count
        output[len(output) - literal_count - 1] = (literal_count - 1) & 0xFF
        if literal_count == 0:
            output.pop()  # No control byte is needed between adjacent matches.
        elif reserve_next:
            output.append(0)  # A full 32-byte run is followed by another run.
        literal_count = 0

    while source < len(data) - 2:
        bucket = _hash3(data, source)
        previous = history[bucket]
        history[bucket] = source
        distance = source - previous - 1 if previous is not None else 0x2000
        if not (
            distance < 0x2000
            and previous is not None
            and previous > 0
            and data[previous:previous + 3] == data[source:source + 3]
        ):
            literal_count += 1
            output.append(data[source])
            source += 1
            if literal_count == 0x20:
                finish_literal_run(reserve_next=True)
            if len(output) > output_capacity:
                return b""
            continue

        finish_literal_run()
        limit = min(len(data) - source - 2, 0x108)
        matched = 2
        while True:
            matched += 1
            if matched >= limit or data[previous + matched] != data[source + matched]:
                break
        length_code = matched - 2
        source += 1
        if length_code < 7:
            output.append(((distance >> 8) + (length_code << 5)) & 0xFF)
        else:
            output.extend((((distance >> 8) + 0xE0) & 0xFF, length_code - 7))
        output.append(distance & 0xFF)
        output.append(0)  # Reserve a literal-run control byte after the match.
        source += length_code + 1

        # The native fast path indexes only the final two positions covered by
        # a match rather than every position inside it.
        if source < len(data) - 2:
            source -= 2
            history[_hash3(data, source)] = source
            source += 1
            history[_hash3(data, source)] = source
            source += 1
        if len(output) > output_capacity:
            return b""

    while source < len(data):
        literal_count += 1
        output.append(data[source])
        source += 1
        if literal_count == 0x20:
            finish_literal_run(reserve_next=True)
    finish_literal_run()
    if len(output) > output_capacity:
        return b""
    return bytes(output)


def transform_native_write_block(data: bytes, block_index: int, block_count: int) -> bytes:
    """Apply the four-table substitution used before native-write framing."""
    if len(data) != _WRITE_BLOCK_SIZE:
        raise ValueError("native-write transform requires exactly 4096 bytes")
    if not 0 <= block_index < block_count:
        raise ValueError("invalid block index/count")
    result = bytearray(len(data))
    for offset in range(0, len(data), 4):
        original = data[offset:offset + 4]
        preserve = (
            (block_index == 1 and offset < 0x24)
            or (block_index == block_count - 1 and offset >= 0xFDC)
        )
        if preserve:
            result[offset:offset + 4] = original
            continue
        b0, b1, b2, b3 = original
        u0 = _WRITE_TABLES[0][(b0 & 0xF0) | (b2 >> 4)]
        u1 = _WRITE_TABLES[1][((b0 & 0x0F) << 4) | (b2 & 0x0F)]
        u2 = _WRITE_TABLES[2][(b1 & 0xF0) | (b3 >> 4)]
        u3 = _WRITE_TABLES[3][((b1 & 0x0F) << 4) | (b3 & 0x0F)]
        result[offset:offset + 4] = bytes((
            (u0 & 0xF0) | (u1 >> 4),
            (u2 & 0xF0) | (u3 >> 4),
            ((u0 & 0x0F) << 4) | (u1 & 0x0F),
            ((u2 & 0x0F) << 4) | (u3 & 0x0F),
        ))
    return bytes(result)


def frame_native_write_block(transformed: bytes) -> bytes:
    """Frame one transformed block exactly as the helper at 0x012405D8."""
    if len(transformed) != _WRITE_BLOCK_SIZE:
        raise ValueError("native-write framing requires exactly 4096 bytes")
    compressed = compress_native_write_block(transformed)
    if compressed:
        return b"\x5A\x56\x01" + len(compressed).to_bytes(2, "big") + len(transformed).to_bytes(2, "big") + compressed
    return b"\x5A\x56\x00" + len(transformed).to_bytes(2, "big") + transformed


def encode_native_write_stream(data: bytes) -> list[bytes]:
    """Return the per-block records passed to the native chunk transmitter.

    Like the recovered application loop, this processes floor(size/4096)
    complete blocks and ignores a trailing partial block. No ECU I/O is done.
    """
    block_count = len(data) // _WRITE_BLOCK_SIZE
    return [
        frame_native_write_block(transform_native_write_block(
            data[index * _WRITE_BLOCK_SIZE:(index + 1) * _WRITE_BLOCK_SIZE],
            index,
            block_count,
        ))
        for index in range(block_count)
    ]


def decompress_native_write_block(data: bytes, original_len: int) -> bytes:
    """Decode the LZ representation emitted by compress_native_write_block.

    This is an offline inverse model derived from the recovered encoder. It is
    not claimed to be the ECU's own decompression routine.
    """
    if original_len < 0:
        raise ValueError("original length cannot be negative")
    output = bytearray()
    source = 0
    while source < len(data):
        control = data[source]
        source += 1
        if control < 0x20:
            count = control + 1
            if source + count > len(data):
                raise ValueError("truncated literal run")
            output.extend(data[source:source + count])
            source += count
        else:
            length_code = control >> 5
            if length_code == 7:
                if source >= len(data):
                    raise ValueError("truncated long match length")
                length_code = 7 + data[source]
                source += 1
            if source >= len(data):
                raise ValueError("truncated match distance")
            distance = ((control & 0x1F) << 8) | data[source]
            source += 1
            distance += 1
            if distance > len(output):
                raise ValueError("match distance exceeds available history")
            for _ in range(length_code + 2):
                output.append(output[-distance])
        if len(output) > original_len:
            raise ValueError("decompressed data exceeds declared original length")
    if source != len(data) or len(output) != original_len:
        raise ValueError("compressed stream length or original length mismatch")
    return bytes(output)


_WRITE_INVERSE_TABLES = tuple(
    bytes(table.index(value) for value in range(256))
    for table in _WRITE_TABLES
)


def inverse_transform_native_write_block(data: bytes, block_index: int, block_count: int) -> bytes:
    """Invert transform_native_write_block for one complete 4 KiB block."""
    if len(data) != _WRITE_BLOCK_SIZE:
        raise ValueError("native-write inverse transform requires exactly 4096 bytes")
    if not 0 <= block_index < block_count:
        raise ValueError("invalid block index/count")
    result = bytearray(len(data))
    for offset in range(0, len(data), 4):
        transformed = data[offset:offset + 4]
        preserve = (
            (block_index == 1 and offset < 0x24)
            or (block_index == block_count - 1 and offset >= 0xFDC)
        )
        if preserve:
            result[offset:offset + 4] = transformed
            continue
        o0, o1, o2, o3 = transformed
        u0 = (o0 & 0xF0) | (o2 >> 4)
        u1 = ((o0 & 0x0F) << 4) | (o2 & 0x0F)
        u2 = (o1 & 0xF0) | (o3 >> 4)
        u3 = ((o1 & 0x0F) << 4) | (o3 & 0x0F)
        i0 = _WRITE_INVERSE_TABLES[0][u0]
        i1 = _WRITE_INVERSE_TABLES[1][u1]
        i2 = _WRITE_INVERSE_TABLES[2][u2]
        i3 = _WRITE_INVERSE_TABLES[3][u3]
        result[offset:offset + 4] = bytes((
            (i0 & 0xF0) | (i1 >> 4),
            (i2 & 0xF0) | (i3 >> 4),
            ((i0 & 0x0F) << 4) | (i1 & 0x0F),
            ((i2 & 0x0F) << 4) | (i3 & 0x0F),
        ))
    return bytes(result)
