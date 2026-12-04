import argparse
import json
import struct
from pathlib import Path


def prepare(source: Path, destination: Path) -> None:
    if source.resolve() == destination.resolve():
        raise ValueError('Source model must remain untouched')
    data = source.read_bytes()
    if len(data) < 20:
        raise ValueError('Expected a complete glTF 2 binary model')
    magic, version, length = struct.unpack_from('<4sII', data)
    if magic != b'glTF' or version != 2 or length != len(data):
        raise ValueError('Expected a complete glTF 2 binary model')
    chunks = []
    offset = 12
    while offset < len(data):
        if offset + 8 > len(data):
            raise ValueError('Truncated GLB chunk header')
        size, kind = struct.unpack_from('<II', data, offset)
        offset += 8
        if size % 4 or offset + size > len(data):
            raise ValueError('Invalid GLB chunk size')
        chunks.append((kind, data[offset:offset + size]))
        offset += size
    if offset != len(data) or chunks[0][0] != 0x4E4F534A:
        raise ValueError('Invalid GLB chunk layout')
    model = json.loads(chunks[0][1])
    nodes = model.get('nodes', [])
    required = {'_00_stackchan450_1', '_00_stackchan450_2', '_00_stackchan450_3'}
    if not required.issubset({node.get('name') for node in nodes}):
        raise ValueError('Robot head, joint, or foundation is missing')
    helpers = {i for i, node in enumerate(nodes)
               if node.get('name', '').lower() == 'plane' or 'camera' in node
               or 'KHR_lights_punctual' in node.get('extensions', {})}
    for parent in [*nodes, *model.get('scenes', [])]:
        key = 'children' if 'children' in parent else 'nodes'
        if key in parent:
            parent[key] = [i for i in parent[key] if i not in helpers]
    encoded = json.dumps(model, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    chunks[0] = (chunks[0][0], encoded + b' ' * (-len(encoded) % 4))
    payload = b''.join(struct.pack('<II', len(chunk), kind) + chunk for kind, chunk in chunks)
    destination.write_bytes(struct.pack('<4sII', b'glTF', 2, 12 + len(payload)) + payload)
    print(f'Built robot model: {len(data)} -> {12 + len(payload)} bytes; original geometry retained')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    prepare(args.source, args.destination)
