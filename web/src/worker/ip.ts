function ipv4Bytes(text: string): number[] | null {
  const parts = text.split(".");
  if (parts.length !== 4) return null;
  const bytes: number[] = [];
  for (const part of parts) {
    if (!/^\d{1,3}$/.test(part)) return null;
    const value = Number(part);
    if (value > 255) return null;
    bytes.push(value);
  }
  return bytes;
}

function parsePieces(text: string, allowIpv4: boolean): number[] | null {
  if (text === "") return [];
  const parts = text.split(":");
  const groups: number[] = [];
  for (let index = 0; index < parts.length; index += 1) {
    const part = parts[index]!;
    if (part === "") return null;
    if (part.includes(".")) {
      if (!allowIpv4 || index !== parts.length - 1) return null;
      const bytes = ipv4Bytes(part);
      if (bytes === null) return null;
      groups.push((bytes[0]! << 8) + bytes[1]!, (bytes[2]! << 8) + bytes[3]!);
    } else {
      if (!/^[0-9A-Fa-f]{1,4}$/.test(part)) return null;
      groups.push(Number.parseInt(part, 16));
    }
  }
  return groups;
}

function ipv6Groups(address: string): number[] | null {
  if (!/^[0-9A-Fa-f:.]+$/.test(address)) return null;
  const compressed = address.split("::");
  if (compressed.length > 2) return null;
  if (compressed.length === 1) {
    const groups = parsePieces(address, true);
    return groups !== null && groups.length === 8 ? groups : null;
  }
  const left = parsePieces(compressed[0]!, false);
  const right = parsePieces(compressed[1]!, true);
  if (left === null || right === null) return null;
  const missing = 8 - left.length - right.length;
  if (missing < 1) return null;
  return [...left, ...new Array<number>(missing).fill(0), ...right];
}

export function normalizeBucketAddress(address: string): string {
  if (ipv4Bytes(address) !== null) return address;
  const groups = ipv6Groups(address);
  if (groups === null) return address;
  if (groups.slice(0, 5).every((group) => group === 0) && groups[5] === 0xffff) {
    const high = groups[6]!;
    const low = groups[7]!;
    return `${high >> 8}.${high & 255}.${low >> 8}.${low & 255}`;
  }
  return groups.slice(0, 4).map((group) => group.toString(16).padStart(4, "0")).join(":");
}
