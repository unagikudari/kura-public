/** Zip archives dropped like folders (owner 2026-12-01 「zip のドロップ対応」).
 *
 * Only the archive's directory is read when it is dropped: the end record and the
 * central directory are small slices at the end of the file. A member's bytes are read
 * when that member is uploaded (open()), one at a time, so a large archive never sits
 * expanded in memory. Stored members are slices of the dropped file; deflated ones go
 * through the browser's own DecompressionStream('deflate-raw') — no zip library.
 * https://pkware.cachefly.net/webdocs/casestudies/APPNOTE.TXT (4.3 file format)
 */
import type { ImportFile } from './importFiles.ts';

export type ZipText = {
  notZip: (name: string) => string;
  broken: (name: string, reason: string) => string;
  encrypted: string;
  method: (method: number) => string;
  truncated: string;
  sizeMismatch: string;
  crcMismatch: string;
};

export class ZipError extends Error {}

const EOCD = 0x06054b50, EOCD64 = 0x06064b50, EOCD64_LOCATOR = 0x07064b50, CENTRAL = 0x02014b50, LOCAL = 0x04034b50;
const MAX_COMMENT = 0xffff;
const MEDIA_TYPES: Record<string, string> = {
  jpg: 'image/jpeg', jpeg: 'image/jpeg', png: 'image/png', webp: 'image/webp', gif: 'image/gif',
  avif: 'image/avif', bmp: 'image/bmp', tif: 'image/tiff', tiff: 'image/tiff',
  webm: 'video/webm', mp4: 'video/mp4', m4v: 'video/mp4', mov: 'video/quicktime',
};

export function isZip(file: File) {
  return file.type === 'application/zip' || file.type === 'application/x-zip-compressed' || /\.zip$/i.test(file.name);
}

async function bytes(blob: Blob, start: number, end: number) {
  return new DataView(await blob.slice(start, end).arrayBuffer());
}

function u64(view: DataView, at: number) {
  const value = view.getBigUint64(at, true);
  if (value > BigInt(Number.MAX_SAFE_INTEGER)) throw new ZipError('size');
  return Number(value);
}

/** A name is UTF-8 when flagged (bit 11) or when it decodes as UTF-8; archives made on
 * Japanese Windows store Shift_JIS without the flag. Info-ZIP's Unicode Path (0x7075) wins. */
function memberName(raw: Uint8Array, flags: number, extra: Uint8Array) {
  for (let at = 0; at + 4 <= extra.length;) {
    const id = extra[at] | (extra[at + 1] << 8), size = extra[at + 2] | (extra[at + 3] << 8);
    if (id === 0x7075 && size > 5 && extra[at + 4] === 1) return new TextDecoder().decode(extra.subarray(at + 9, at + 4 + size));
    at += 4 + size;
  }
  if (flags & 0x800) return new TextDecoder().decode(raw);
  try { return new TextDecoder('utf-8', { fatal: true }).decode(raw); }
  catch { return new TextDecoder('shift_jis').decode(raw); }
}

type Member = { path: string; method: number; flags: number; crc: number; compressed: number; size: number; local: number };

/** The archive's member list, from its central directory. Throws ZipError with the reason. */
export async function zipMembers(zip: Blob, text: ZipText): Promise<Member[]> {
  const tailStart = Math.max(0, zip.size - (22 + MAX_COMMENT));
  const tail = await bytes(zip, tailStart, zip.size);
  let end = -1;
  for (let at = tail.byteLength - 22; at >= 0; at--) {
    if (tail.getUint32(at, true) === EOCD) { end = at; break; }
  }
  if (end < 0) throw new ZipError(text.truncated);
  let count = tail.getUint16(end + 10, true), dirSize = tail.getUint32(end + 12, true), dirStart = tail.getUint32(end + 16, true);
  if (count === 0xffff || dirSize === 0xffffffff || dirStart === 0xffffffff) {
    // ZIP64: the locator sits just before the end record and points at the 64-bit one.
    const locator = end - 20;
    if (locator < 0 || tail.getUint32(locator, true) !== EOCD64_LOCATOR) throw new ZipError(text.truncated);
    const at = u64(tail, locator + 8);
    const record = await bytes(zip, at, at + 56);
    if (record.byteLength < 56 || record.getUint32(0, true) !== EOCD64) throw new ZipError(text.truncated);
    count = u64(record, 32); dirSize = u64(record, 40); dirStart = u64(record, 48);
  }
  if (dirStart + dirSize > zip.size) throw new ZipError(text.truncated);
  const dir = new Uint8Array(await zip.slice(dirStart, dirStart + dirSize).arrayBuffer());
  const view = new DataView(dir.buffer);
  const members: Member[] = [];
  let at = 0;
  for (let i = 0; i < count; i++) {
    if (at + 46 > dir.length || view.getUint32(at, true) !== CENTRAL) throw new ZipError(text.truncated);
    const flags = view.getUint16(at + 8, true), method = view.getUint16(at + 10, true), crc = view.getUint32(at + 16, true);
    let compressed = view.getUint32(at + 20, true), size = view.getUint32(at + 24, true);
    const nameLength = view.getUint16(at + 28, true), extraLength = view.getUint16(at + 30, true), commentLength = view.getUint16(at + 32, true);
    let local = view.getUint32(at + 42, true);
    const raw = dir.subarray(at + 46, at + 46 + nameLength), extra = dir.subarray(at + 46 + nameLength, at + 46 + nameLength + extraLength);
    if (at + 46 + nameLength + extraLength > dir.length) throw new ZipError(text.truncated);
    // ZIP64 extra field (0x0001): the 64-bit values, in order, for each field that was saturated.
    for (let e = 0; e + 4 <= extra.length;) {
      const id = extra[e] | (extra[e + 1] << 8), length = extra[e + 2] | (extra[e + 3] << 8);
      if (id === 0x0001) {
        const x = new DataView(extra.buffer, extra.byteOffset + e + 4, length);
        let o = 0;
        if (size === 0xffffffff) { size = u64(x, o); o += 8; }
        if (compressed === 0xffffffff) { compressed = u64(x, o); o += 8; }
        if (local === 0xffffffff) { local = u64(x, o); o += 8; }
      }
      e += 4 + length;
    }
    const path = memberName(raw, flags, extra).replace(/\\/g, '/').replace(/^\/+/, '');
    members.push({ path, method, flags, crc, compressed, size, local });
    at += 46 + nameLength + extraLength + commentLength;
  }
  return members.filter(member => member.path && !member.path.endsWith('/'));
}

const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    table[n] = c >>> 0;
  }
  return table;
})();

/** Reads one member into a File, checking its length and CRC-32 against the directory. */
export async function openMember(zip: Blob, member: Member, text: ZipText): Promise<File> {
  if (member.flags & 1) throw new ZipError(text.encrypted);
  if (member.method !== 0 && member.method !== 8) throw new ZipError(text.method(member.method));
  const header = await bytes(zip, member.local, member.local + 30);
  if (header.byteLength < 30 || header.getUint32(0, true) !== LOCAL) throw new ZipError(text.truncated);
  const start = member.local + 30 + header.getUint16(26, true) + header.getUint16(28, true);
  if (start + member.compressed > zip.size) throw new ZipError(text.truncated);
  const data = zip.slice(start, start + member.compressed);
  let body: ReadableStream<Uint8Array> = data.stream();
  if (member.method === 8) body = body.pipeThrough(new DecompressionStream('deflate-raw') as unknown as TransformStream<Uint8Array, Uint8Array>);
  let crc = 0xffffffff, length = 0;
  const parts: Uint8Array[] = [];
  const reader = body.getReader();
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      length += value.length;
      // Never hold more than the directory promised (a bomb or a lying header stops here).
      if (length > member.size) throw new ZipError(text.sizeMismatch);
      for (let i = 0; i < value.length; i++) crc = CRC_TABLE[(crc ^ value[i]) & 0xff] ^ (crc >>> 8);
      parts.push(value);
    }
  } catch (e) {
    if (e instanceof ZipError) throw e;
    throw new ZipError(text.truncated);
  } finally {
    reader.releaseLock();
  }
  if (length !== member.size) throw new ZipError(text.sizeMismatch);
  if (((crc ^ 0xffffffff) >>> 0) !== member.crc) throw new ZipError(text.crcMismatch);
  const name = member.path.split('/').at(-1)!;
  return new File(parts as BlobPart[], name, { type: MEDIA_TYPES[name.split('.').at(-1)!.toLowerCase()] ?? '' });
}

/** Replaces each dropped zip by its members, named `<zip path>/<member path>`. A member is a
 * lazy handle: `file` is an empty placeholder carrying the member's name and type (what the
 * plan filters and the panel shows), `open` reads the real bytes at upload time. Members are
 * not opened when they are zips themselves — they stay members and are skipped as unsupported.
 * A broken archive adds its reason to `errors` and contributes no members. */
export async function expandZips(inputs: ImportFile[], text: ZipText): Promise<{ files: ImportFile[]; errors: string[] }> {
  const files: ImportFile[] = [], errors: string[] = [];
  for (const input of inputs) {
    if (!isZip(input.file)) { files.push(input); continue; }
    const zipPath = input.relativePath ?? input.file.name;
    let members: Member[];
    try {
      members = await zipMembers(input.file, text);
    } catch (e) {
      errors.push(e instanceof ZipError ? text.broken(zipPath, e.message) : text.notZip(zipPath));
      continue;
    }
    for (const member of members) {
      const name = member.path.split('/').at(-1)!;
      const placeholder = new File([], name, { type: MEDIA_TYPES[name.split('.').at(-1)!.toLowerCase()] ?? '' });
      files.push({ file: placeholder, relativePath: `${zipPath}/${member.path}`, open: () => openMember(input.file, member, text) });
    }
  }
  return { files, errors };
}
