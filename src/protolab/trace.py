"""Append-only local pcapng observations and atomic publication of annotated copies."""
import hashlib
import json
import os
from pathlib import Path
import struct
import time
import uuid

from pcapng import FileWriter
from pcapng.blocks import SectionHeader, InterfaceDescription, EnhancedPacket

from .privatefile import private_file

SECTION = 0x0A0D0D0A
INTERFACE = 1
PACKET = 6
LOCAL_EVENT = 0x80000042
MAGIC = b"protolab.v1\0"
PDU = bytes.fromhex("000c00046461746100000000")  # Exported PDU, dissector 'data'
MAX_BLOCK = 4 * 1024 * 1024


def padded(value):
    return value + bytes(-len(value) % 4)


def option(code, value):
    if len(value) > 65535:
        raise ValueError("pcapng option too large")
    return struct.pack("<HH", code, len(value)) + padded(value)


def block(kind, body):
    size = len(body) + 12
    if size > MAX_BLOCK:
        raise ValueError("pcapng block too large")
    return struct.pack("<II", kind, size) + body + struct.pack("<I", size)


def blocks(stream):
    while head := stream.read(8):
        if len(head) != 8:
            raise ValueError("truncated block header")
        kind, size = struct.unpack("<II", head)
        if size < 12 or size > MAX_BLOCK or size % 4:
            raise ValueError("invalid block size")
        tail = stream.read(size - 8)
        if len(tail) != size - 8 or tail[-4:] != struct.pack("<I", size):
            raise ValueError("truncated or damaged block")
        yield kind, tail[:-4]


def unpack_event(body):
    if not body.startswith(MAGIC):
        raise ValueError("unknown event schema")
    return json.loads(body[len(MAGIC):].rstrip(b"\0"))


class Trace:
    """Runtime serializes writer operations in one worker."""
    def __init__(self, path, run_id, *, network=False):
        self.path = Path(path)
        self.partial = Path(str(path) + ".partial")
        if self.path.exists():
            raise FileExistsError(self.path)
        self.stream = private_file(self.partial)
        self.sequence = self.packets = 0
        try:
            self.section = SectionHeader(endianness="<")
            self.section.new_member(InterfaceDescription, link_type=252, snaplen=262144,
                                    options={"if_name": "protolab.application"})
            if network:
                self.section.new_member(InterfaceDescription, link_type=1, snaplen=65535,
                                        options={"if_name": "protolab.isolated-ethernet"})
            self.writer = FileWriter(self.stream, self.section)
            self.event("start", run=run_id)
        except BaseException:
            self.stream.close()
            raise

    def event(self, kind, **fields):
        self.sequence += 1
        record = dict(fields, kind=kind, sequence=self.sequence, mono_ns=time.monotonic_ns())
        body = json.dumps(record, ensure_ascii=False, allow_nan=False).encode()
        self.stream.write(block(LOCAL_EVENT, padded(MAGIC + body)))
        self.stream.flush()
        return record

    def packet(self, direction, data, peer, local, comment="", attempt=None, *, interface=0):
        self.packets += 1
        stamp = time.time_ns() // 1000
        options = {"epb_packetid": self.packets}
        if comment:
            options["opt_comment"] = comment
        packet = self.section.new_member(EnhancedPacket, timestamp_high=stamp >> 32,
                                         timestamp_low=stamp & 0xffffffff,
                                         interface_id=interface, packet_data=(PDU if interface == 0 else b"") + data, options=options)
        self.writer.write_block(packet)
        return self.event("packet", packet=self.packets, direction=direction, peer=peer,
                          local=local, interface=interface, attempt=attempt, sha256=hashlib.sha256(data).hexdigest())

    def close(self, complete):
        try:
            self.event("end", packets=self.packets, complete=complete)
            os.fsync(self.stream.fileno())
        finally:
            self.stream.close()
        if complete:
            seal(self.partial, self.path)


def seal(source, destination):
    # Retain offsets, not payloads or annotation text, as the run grows.
    offsets = {}
    with open(source, "rb") as reader:
        for kind, body in blocks(reader):
            if kind == LOCAL_EVENT:
                record = unpack_event(body)
                if record["kind"] == "annotation":
                    offsets[record["packet"]] = reader.tell() - len(body) - 4
    temporary = destination.with_name(destination.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with private_file(temporary) as out, open(source, "rb") as reader, open(source, "rb") as lookup:
            number = 0
            checksum = hashlib.sha256()
            for kind, body in blocks(reader):
                if kind == PACKET:
                    number += 1
                    if number in offsets:
                        lookup.seek(offsets[number] - 8)
                        annotation = unpack_event(next(blocks(lookup))[1])
                        length = struct.unpack_from("<I", body, 12)[0]
                        offset = 20 + ((length + 3) & ~3)
                        body = body[:offset] + option(1, annotation["comment"].encode()) + body[offset:]
                if kind == LOCAL_EVENT:
                    event = unpack_event(body)
                    if event["kind"] == "end":
                        event["archiveSha256"] = checksum.hexdigest()
                        body = padded(MAGIC + json.dumps(event).encode())
                encoded = block(kind, body)
                out.write(encoded)
                checksum.update(encoded)
            out.flush()
            os.fsync(out.fileno())
        if not inspect(temporary)["complete"]:
            raise ValueError("sealed trace failed validation")
        os.link(temporary, destination)  # Atomic no-overwrite publication.
        source.unlink()
    finally:
        temporary.unlink(missing_ok=True)


def inspect(path):
    digest = None
    packets = sequence = 0
    final = None
    checksum = hashlib.sha256()
    seen = 0
    attempts = set()
    interfaces = []
    with open(path, "rb") as stream:
        for kind, body in blocks(stream):
            if seen == 0 and (kind != SECTION or body[:4] != struct.pack("<I", 0x1A2B3C4D)):
                raise ValueError("missing section header")
            if seen == 1 and (kind != INTERFACE or body[:2] != struct.pack("<H", 252)):
                raise ValueError("missing exported PDU interface")
            if kind == INTERFACE:
                interfaces.append(struct.unpack_from("<H", body)[0])
            seen += 1
            if final is not None:
                raise ValueError("unexpected data after end")
            if kind == PACKET:
                if digest is not None or len(body) < 20:
                    raise ValueError("missing packet metadata")
                length = struct.unpack_from("<I", body, 12)[0]
                frame = body[20:20 + length]
                interface = struct.unpack_from("<I", body)[0]
                if interface >= len(interfaces) or interfaces[interface] not in (1, 252):
                    raise ValueError("unknown observation interface")
                prefix = PDU if interfaces[interface] == 252 else b""
                if len(frame) != length or not frame.startswith(prefix):
                    raise ValueError("invalid application observation")
                packets += 1
                digest = hashlib.sha256(frame[len(prefix):]).hexdigest()
            elif kind == LOCAL_EVENT:
                record = unpack_event(body)
                sequence += 1
                if record["sequence"] != sequence or sequence == 1 and record["kind"] != "start":
                    raise ValueError("event sequence mismatch")
                if record["kind"] == "send_attempt":
                    attempts.add(sequence)
                if record["kind"] == "send_error" or (record["kind"] == "packet" and record["direction"] == "send"):
                    attempt = record["attempt"]
                    if attempt not in attempts:
                        raise ValueError("invalid send attempt reference")
                    attempts.remove(attempt)
                if record["kind"] == "packet":
                    if digest != record["sha256"] or packets != record["packet"]:
                        raise ValueError("packet identity mismatch")
                    digest = None
                elif record["kind"] == "end":
                    final = record
                    if final.get("archiveSha256") and final["archiveSha256"] != checksum.hexdigest():
                        raise ValueError("archive checksum mismatch")
            checksum.update(block(kind, body))
    return {"packets": packets, "events": sequence,
            "complete": bool(final and final.get("archiveSha256") and final["complete"] and final["packets"] == packets and digest is None and not attempts)}


def records(path, *, packet=None, after=0):
    """Read the stable local event stream without importing protocol packages."""
    with open(path, "rb") as stream:
        ordinal = 0
        for kind, body in blocks(stream):
            if kind == PACKET:
                ordinal += 1
                if packet == ordinal:
                    captured = struct.unpack_from("<I", body, 12)[0]
                    offset = 20 if struct.unpack_from("<I", body)[0] else 20 + len(PDU)
                    yield {"packet": ordinal, "payload": body[offset:20 + captured].hex()}
            elif kind == LOCAL_EVENT:
                event = unpack_event(body)
                if event["sequence"] > after and (packet is None or event.get("packet") == packet):
                    yield event


def recover(source, destination):
    """Copy whole readable blocks. Never certify a recovered subset as complete."""
    count = 0
    with open(source, "rb") as reader, private_file(destination) as out:
        try:
            for kind, body in blocks(reader):
                if not count and kind != SECTION:
                    raise ValueError("missing section header")
                if kind == LOCAL_EVENT and unpack_event(body)["kind"] == "end":
                    break
                out.write(block(kind, body))
                count += 1
        except ValueError:
            if count < 2:
                raise
        out.flush()
        os.fsync(out.fileno())
    return {"blocksRecovered": count, "complete": False}
