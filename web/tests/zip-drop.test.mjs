import assert from 'node:assert/strict';
import test from 'node:test';
import { deflateRawSync, crc32 } from 'node:zlib';
import { expandZips, openMember, zipMembers } from '../src/lib/collector/zipFiles.ts';
import { planDropImport } from '../src/lib/dropImport.ts';
import { messagesFor } from '../src/lib/i18n/index.ts';

const m = messagesFor('ja');
const text = m.home.drop.zip;
const SJIS_IMAGE = Buffer.from([0x89, 0xe6, 0x91, 0x9c]);   // 「画像」 in Shift_JIS

/** A minimal zip writer: stored or deflated members, optional UTF-8 flag, raw name bytes,
 * optional encryption flag and ZIP64 records, so each test states exactly what it reads. */
function zip(members, { zip64 = false } = {}) {
  const locals = [], central = [];
  let offset = 0;
  for (const member of members) {
    const name = Buffer.isBuffer(member.name) ? member.name : Buffer.from(member.name);
    const data = Buffer.from(member.data ?? '');
    const body = member.deflate ? deflateRawSync(data) : data;
    const flags = (member.utf8 ? 0x800 : 0) | (member.encrypted ? 1 : 0);
    const method = member.method ?? (member.deflate ? 8 : 0);
    const crc = member.crc ?? crc32(data);
    const local = Buffer.alloc(30);
    local.writeUInt32LE(0x04034b50, 0); local.writeUInt16LE(20, 4); local.writeUInt16LE(flags, 6);
    local.writeUInt16LE(method, 8); local.writeUInt32LE(crc, 14);
    local.writeUInt32LE(body.length, 18); local.writeUInt32LE(data.length, 22); local.writeUInt16LE(name.length, 26);
    locals.push(local, name, body);
    const extra = zip64 ? Buffer.alloc(28) : Buffer.alloc(0);
    if (zip64) {
      extra.writeUInt16LE(1, 0); extra.writeUInt16LE(24, 2);
      extra.writeBigUInt64LE(BigInt(data.length), 4); extra.writeBigUInt64LE(BigInt(body.length), 12); extra.writeBigUInt64LE(BigInt(offset), 20);
    }
    const entry = Buffer.alloc(46);
    entry.writeUInt32LE(0x02014b50, 0); entry.writeUInt16LE(45, 4); entry.writeUInt16LE(20, 6); entry.writeUInt16LE(flags, 8);
    entry.writeUInt16LE(method, 10); entry.writeUInt32LE(crc, 16);
    entry.writeUInt32LE(zip64 ? 0xffffffff : body.length, 20); entry.writeUInt32LE(zip64 ? 0xffffffff : data.length, 24);
    entry.writeUInt16LE(name.length, 28); entry.writeUInt16LE(extra.length, 30);
    entry.writeUInt32LE(zip64 ? 0xffffffff : offset, 42);
    central.push(entry, name, extra);
    offset += 30 + name.length + body.length;
  }
  const dir = Buffer.concat(central);
  const tail = [];
  if (zip64) {
    const record = Buffer.alloc(56);
    record.writeUInt32LE(0x06064b50, 0); record.writeBigUInt64LE(44n, 4);
    record.writeBigUInt64LE(BigInt(members.length), 24); record.writeBigUInt64LE(BigInt(members.length), 32);
    record.writeBigUInt64LE(BigInt(dir.length), 40); record.writeBigUInt64LE(BigInt(offset), 48);
    const locator = Buffer.alloc(20);
    locator.writeUInt32LE(0x07064b50, 0); locator.writeBigUInt64LE(BigInt(offset + dir.length), 8); locator.writeUInt32LE(1, 16);
    tail.push(record, locator);
  }
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0);
  end.writeUInt16LE(zip64 ? 0xffff : members.length, 8); end.writeUInt16LE(zip64 ? 0xffff : members.length, 10);
  end.writeUInt32LE(zip64 ? 0xffffffff : dir.length, 12); end.writeUInt32LE(zip64 ? 0xffffffff : offset, 16);
  return Buffer.concat([...locals, dir, ...tail, end]);
}
const asFile = (bytes, name = 'book.zip', type = 'application/zip') => new File([bytes], name, { type });

test('a small zip becomes its media, named zip/path, read only when uploaded', async () => {
  const bytes = zip([
    { name: 'ch1/10.jpg', data: 'ten', deflate: true }, { name: 'ch1/2.png', data: 'two' },
    { name: 'ch1/', data: '' }, { name: 'ch1/notes.txt', data: 'note' }, { name: 'clip.webm', data: 'video'.repeat(200), deflate: true },
  ]);
  const real = asFile(bytes);
  const reads = [];
  // Count what is read: dropping must touch only the directory at the end, never member data.
  const spy = { name: real.name, type: real.type, size: real.size, slice: (a, b) => { reads.push([a, b]); return real.slice(a, b); } };
  const { files, errors } = await expandZips([{ file: spy }, { file: new File(['x'], 'loose.jpg') }], text);
  assert.deepEqual(errors, []);
  const directoryStart = bytes.readUInt32LE(bytes.length - 6);
  assert.ok(reads.every(([a]) => a >= Math.min(directoryStart, Math.max(0, bytes.length - 22 - 0xffff))));
  assert.ok(reads.length <= 2, `dropping read ${reads.length} ranges`);
  const plan = planDropImport(files, m);
  assert.equal(plan.skipped, 1);                                     // notes.txt; the directory entry is not a file
  assert.deepEqual(plan.files.map(f => f.relativePath ?? f.file.name),
    ['book.zip/ch1/2.png', 'book.zip/ch1/10.jpg', 'book.zip/clip.webm', 'loose.jpg']);
  const ten = await plan.files[1].open();
  assert.equal(ten.name, '10.jpg'); assert.equal(ten.type, 'image/jpeg'); assert.equal(await ten.text(), 'ten');
  assert.equal(await (await plan.files[0].open()).text(), 'two');
  assert.equal((await plan.files[2].open()).size, 1000);
});

test('a zip inside a zip is not opened: it is one unsupported member', async () => {
  const inner = zip([{ name: 'deep.jpg', data: 'deep' }]);
  const { files, errors } = await expandZips([{ file: asFile(zip([{ name: 'a.jpg', data: 'a' }, { name: 'inner.zip', data: inner }]), 'outer.zip', '') }], text);
  assert.deepEqual(errors, []);
  assert.deepEqual(files.map(f => f.relativePath), ['outer.zip/a.jpg', 'outer.zip/inner.zip']);
  const plan = planDropImport(files, m);
  assert.deepEqual(plan.files.map(f => f.relativePath), ['outer.zip/a.jpg']);
  assert.equal(plan.skipped, 1);
});

test('a broken zip says why and adds nothing; a damaged member fails alone', async () => {
  const good = zip([{ name: 'a.jpg', data: 'aaaa' }, { name: 'b.jpg', data: 'bbbb', deflate: true }]);
  const notZip = await expandZips([{ file: asFile(Buffer.from('this is not a zip at all'), 'fake.zip') }], text);
  assert.equal(notZip.files.length, 0);
  assert.match(notZip.errors[0], /^fake\.zip: zip を読めません（ファイルが途中で切れているか壊れています）/);
  const cut = await expandZips([{ file: asFile(good.subarray(0, good.length - 30), 'cut.zip') }], text);
  assert.equal(cut.files.length, 0); assert.match(cut.errors[0], /cut\.zip/);
  const kept = await expandZips([{ file: asFile(good.subarray(0, good.length - 30), 'cut.zip') }, { file: new File(['x'], 'ok.jpg') }], text);
  assert.deepEqual(kept.files.map(f => f.file.name), ['ok.jpg']);   // other drops still go ahead

  const flipped = Buffer.from(good); flipped[30 + 'a.jpg'.length] ^= 0xff;   // first byte of a.jpg's data
  const members = await expandZips([{ file: asFile(flipped) }], text);
  await assert.rejects(members.files[0].open(), /チェックサム/);
  assert.equal(await (await members.files[1].open()).text(), 'bbbb');

  const locked = await zipMembers(asFile(zip([{ name: 'x.jpg', data: 'x', encrypted: true }])), text);
  await assert.rejects(openMember(asFile(zip([{ name: 'x.jpg', data: 'x', encrypted: true }])), locked[0], text), /パスワード/);
  const bzip = zip([{ name: 'y.jpg', data: 'y', method: 12 }]);
  await assert.rejects(openMember(asFile(bzip), (await zipMembers(asFile(bzip), text))[0], text), /圧縮方式 12/);
  const liar = zip([{ name: 'z.jpg', data: 'zzzz', crc: 1 }]);
  await assert.rejects(openMember(asFile(liar), (await zipMembers(asFile(liar), text))[0], text), /チェックサム/);
});

test('Japanese names: UTF-8 flagged, unflagged UTF-8 and Shift_JIS from Japanese Windows', async () => {
  const bytes = zip([
    { name: '第1話/画像.jpg', data: 'u', utf8: true },
    { name: '第2話/画像.jpg', data: 'v' },
    { name: Buffer.concat([Buffer.from('3/'), SJIS_IMAGE, Buffer.from('.png')]), data: 's' },
  ]);
  const { files } = await expandZips([{ file: asFile(bytes, '漫画.zip'), relativePath: '棚/漫画.zip' }], text);
  assert.deepEqual(files.map(f => f.relativePath), ['棚/漫画.zip/第1話/画像.jpg', '棚/漫画.zip/第2話/画像.jpg', '棚/漫画.zip/3/画像.png']);
  assert.equal((await files[2].open()).name, '画像.png');
});

test('ZIP64 archives are read from their 64-bit records', async () => {
  const { files, errors } = await expandZips([{ file: asFile(zip([{ name: 'big/1.jpg', data: 'one', deflate: true }, { name: 'big/2.jpg', data: 'two' }], { zip64: true })) }], text);
  assert.deepEqual(errors, []);
  assert.deepEqual(await Promise.all(files.map(async f => (await f.open()).text())), ['one', 'two']);
});

test('both languages say every zip reason', () => {
  for (const lang of ['ja', 'en']) {
    const z = messagesFor(lang).home.drop.zip;
    assert.ok(z.notZip('a') && z.broken('a', 'b') && z.encrypted && z.method(9) && z.truncated && z.sizeMismatch && z.crcMismatch);
  }
});
