// Drawing coordinates: X across the storefront, Y height, Z toward the mall.
// Geometry is synthesized from the reference views. No photo is embedded.
import * as T from './three.bundle.js';

const tau = Math.PI * 2;
const cream = 0xe9dfd0,
  ivory = 0xfffcf3,
  black = 0x202021,
  steel = 0x958c82,
  ink = 0x173635;
const swatches = [
  0x764e38, 0xe3d8c8, 0xb0a191, 0xf3ede0, 0x28262a, 0x685752, 0xc9bca6, 0x3b3633, 0xe1dad0, 0x554436,
  0x302d30, 0x958373,
];
function texture(width, height, draw) {
  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  draw(canvas.getContext('2d'), width, height);
  const tex = new T.CanvasTexture(canvas);
  tex.colorSpace = T.SRGBColorSpace;
  tex.anisotropy = 4;
  return tex;
}
function tiled(dark = true) {
  const tex = texture(768, 768, (c, w, h) => {
    const colors = dark
      ? ['#28272a', '#272529', '#2e2b2c', '#262528', '#312e2e']
      : ['#e8dfd3', '#e7dccb', '#e9dfd0', '#e8ddce'];
    for (let i = 0; i < 12; i++)
      for (let j = 0; j < 12; j++) {
        c.fillStyle = colors[(i * 13 + j * 131 + i * j) % colors.length];
        c.fillRect(i * 64, j * 64, 64, 64);
      }
    c.lineWidth = dark ? 1.5 : 1.05;
    c.strokeStyle = dark ? '#908379' : '#d7cabb';
    for (let i = 0; i <= 12; i++) {
      c.beginPath();
      c.moveTo(i * 64, 0);
      c.lineTo(i * 64, h);
      c.moveTo(0, i * 64);
      c.lineTo(w, i * 64);
      c.stroke();
    }
  });
  tex.wrapS = tex.wrapT = T.RepeatWrapping;
  return tex;
}
function signage(str, fg, bg, size = 55) {
  return texture(768, 146, (c, w, h) => {
    if (bg) {
      c.fillStyle = bg;
      c.beginPath();
      c.roundRect(0, 0, w, h, 40);
      c.fill();
    }
    c.font = 'bold ' + size + 'px Arial, sans-serif';
    c.textBaseline = 'middle';
    c.textAlign = 'center';
    c.fillStyle = fg;
    c.fillText(str, w / 2, h / 2, w - 18);
  });
}
function fashionPanel() {
  return texture(420, 680, (c, w, h) => {
    const grad = c.createLinearGradient(0, 0, 100, h);
    grad.addColorStop(0, '#dddedf');
    grad.addColorStop(0.52, '#f3dfcc');
    grad.addColorStop(1, '#a6a1a4');
    c.fillStyle = grad;
    c.fillRect(0, 0, w, h);
    c.fillStyle = '#fff5df';
    c.beginPath();
    c.arc(210, 268, 164, 0, tau);
    c.fill();
    c.textAlign = 'center';
    c.fillStyle = '#392520';
    c.font = '34px Georgia';
    c.fillText('ANNA ABIGAL', w / 2, 60);
    function poly(color, pts) {
      c.fillStyle = color;
      c.beginPath();
      for (const [x, y] of pts) c.lineTo(x, y);
      c.closePath();
      c.fill();
    }
    poly('#262325', [
      [144, 398],
      [270, 401],
      [294, 568],
      [225, 568],
      [209, 455],
      [197, 568],
      [135, 568],
    ]);
    poly('#632b20', [
      [111, 193],
      [166, 160],
      [208, 179],
      [251, 160],
      [310, 190],
      [343, 360],
      [293, 370],
      [268, 261],
      [298, 453],
      [118, 453],
      [146, 260],
      [122, 366],
      [73, 357],
    ]);
    poly('#af6250', [
      [160, 157],
      [212, 180],
      [252, 150],
      [284, 224],
      [252, 225],
      [270, 250],
      [199, 330],
      [148, 223],
      [171, 219],
      [137, 192],
    ]);
    poly('#321f22', [
      [167, 154],
      [249, 154],
      [207, 298],
    ]);
    c.fillStyle = '#d5aa74';
    for (let i = 0; i < 3; i++) {
      c.beginPath();
      c.arc(201, 332 + i * 36, 5, 0, tau);
      c.fill();
    }
    c.fillStyle = '#ffffff';
    c.font = '19px Arial';
    c.fillText('T H E   E D I T', 210, 638);
  });
}
function build(scene, m) {
  const fixed = new T.Group(),
    front = new T.Group(),
    ceiling = new T.Group(),
    robot = new T.Group(),
    barrier = new T.Group(),
    labels = new T.Group();
  scene.add(fixed, front, ceiling, robot, barrier, labels);
  const mats = new Map(),
    unit = new T.BoxGeometry(1, 1, 1),
    ball = new T.SphereGeometry(1, 14, 10),
    pin = new T.CylinderGeometry(1, 1, 1, 12);
  function mat(color) {
    if (typeof color === 'object') return color;
    if (!mats.has(color))
      mats.set(
        color,
        new T.MeshStandardMaterial({ color, roughness: 0.74, metalness: color === steel ? 0.32 : 0.04 }),
      );
    return mats.get(color);
  }
  function add(parent, geo, color, x, y, z, w = 1, h = 1, d = 1) {
    const obj = new T.Mesh(geo, mat(color));
    obj.position.set(x, y, z);
    obj.scale.set(w, h, d);
    parent.add(obj);
    return obj;
  }
  const box = (p, c, x, y, z, w, h, d) => add(p, unit, c, x, y, z, w, h, d);
  const oval = (p, c, x, y, z, w, h, d) => add(p, ball, c, x, y, z, w, h, d);
  const rod = (p, c, x, y, z, r, h) => add(p, pin, c, x, y, z, r, h, r);
  const group = (p, x, y, z, ry = 0) => {
    const g = new T.Group();
    g.position.set(x, y, z);
    g.rotation.y = ry;
    p.add(g);
    return g;
  };
  const plain = (color) => new T.MeshBasicMaterial({ color });
  const print = (p, tex, x, y, z, w, h) =>
    add(
      p,
      new T.PlaneGeometry(w, h),
      new T.MeshBasicMaterial({ map: tex, transparent: true, depthWrite: false }),
      x,
      y,
      z,
    );
  const glass = new T.MeshStandardMaterial({
    color: 0xc2dcdf,
    transparent: true,
    opacity: 0.14,
    roughness: 0.15,
    depthWrite: false,
    side: T.DoubleSide,
  });
  const chrome = new T.MeshStandardMaterial({ color: 0xb2b1af, roughness: 0.25, metalness: 0.36 });
  const light = plain(0xfff4d9);
  const shadeTexture = texture(128, 128, (c) => {
    const g = c.createRadialGradient(64, 64, 0, 64, 64, 64);
    g.addColorStop(0, '#100907df');
    g.addColorStop(0.68, '#10090780');
    g.addColorStop(1, '#10090700');
    c.fillStyle = g;
    c.fillRect(0, 0, 128, 128);
  });
  const shade = new T.MeshBasicMaterial({
    map: shadeTexture,
    transparent: true,
    opacity: 0.63,
    depthWrite: false,
  });
  const shadow = (p, x, z, w, d) => {
    const sh = add(p, new T.PlaneGeometry(w, d), shade, x, 0.17, z);
    sh.rotation.x = -Math.PI / 2;
  };
  // The shared graphic footprint contains the window, cases, and rails.
  const tiles = tiled();
  tiles.repeat.set(3.7, 2.43);
  const floor = add(
    fixed,
    new T.PlaneGeometry(640, 418),
    new T.MeshStandardMaterial({ map: tiles, roughness: 0.38 }),
    340,
    0,
    229,
  );
  floor.rotation.x = -Math.PI / 2;
  box(fixed, 0x373436, 340, -6, 229, 645, 11, 422);
  box(fixed, cream, 340, 61, 18, 646, 122, 6);
  for (const x of [18, 662]) {
    box(fixed, cream, x, 61, 229, 5, 122, 421);
    box(fixed, 0xf3eadc, x, 122, 229, 10, 3, 424);
    box(fixed, light, x + (x === 18 ? 3 : -3), 112, 229, 3, 2.1, 414);
  }
  box(fixed, light, 340, 112, 22, 635, 2.1, 1);
  box(ceiling, plain(0xe9e0d2), 340, 125, 229, 646, 6, 420);
  for (let x = 74; x < 650; x += 88)
    for (let z = 53; z < 418; z += 84) {
      rod(ceiling, light, x, 121.5, z, 3.2, 1);
      if (x === 250 || x === 514) box(ceiling, steel, x, 121, z - 22, 33, 0.9, 3);
    }
  const facade = tiled(false);
  facade.repeat.set(4.1, 0.42);
  const tileMat = new T.MeshStandardMaterial({ map: facade });
  box(front, tileMat, 340, 131, 437, 651, 52, 15);
  print(front, signage('A N N A   A B I G A L', '#352d28', null, 73), 329, 131, 445.1, 260, 51);
  for (let i = 0; i < 3; i++) box(front, steel, 340, 152 + i * 2, 445, 642, 0.75, 1);
  const marble = texture(1024, 256, (c, w, h) => {
    c.fillStyle = '#ddd9cf';
    c.fillRect(0, 0, w, h);
    for (let i = 0; i < 70; i++) {
      c.beginPath();
      c.moveTo(i * 17, -1);
      c.bezierCurveTo(i * 17 - 90, 72, i * 17 - 10, 211, i * 17 - 180, 256);
      c.strokeStyle = i % 2 ? '#FFF7EF71' : '#53453d1a';
      c.lineWidth = (i % 5) + 0.5;
      c.stroke();
    }
    c.strokeStyle = '#ada69c';
    c.lineWidth = 1;
    for (let i = 0; i < 10; i++) c.strokeRect(i * 120, 0, 120, 119);
  });
  const pavement = add(
    front,
    new T.PlaneGeometry(760, 205),
    new T.MeshStandardMaterial({ map: marble }),
    340,
    -0.3,
    541,
  );
  pavement.rotation.x = -Math.PI / 2;
  const coatGeo = new T.CylinderGeometry(0.76, 1, 1, 9);
  function coat(p, x, y, z, color, len = 30) {
    const g = group(p, x, y, z);
    add(g, coatGeo, color, 0, -len * 0.5, 0, 10, len, 4.3);
    oval(g, color, 0, -1, 0, 10.8, 3.1, 4.3);
    for (const side of [-1, 1]) {
      box(g, color, side * 10.1, -len * 0.36, 0, 4.8, len * 0.75, 6.4).rotation.z = side * 0.16;
      box(g, side < 0 ? color : 0xb8a38d, side * 2.5, -5.1, 3.8, 3.7, 12, 1.6).rotation.z = side * 0.36;
    }
    box(g, 0x403730, 0, -len * 0.6, 4, 0.46, len * 0.77, 0.75);
    return g;
  }
  function rail(p, length, seed) {
    for (const side of [-1, 1]) {
      const x = (side * length) / 2;
      rod(p, chrome, x, 35, 0, 0.92, 69);
      box(p, chrome, x, 1.1, 0, 3, 2.2, 27);
    }
    box(p, chrome, 0, 69, 0, length + 2, 1.7, 1.7);
    const n = Math.max(3, Math.floor(length / 10));
    for (let j = 0; j < n; j++) {
      const t = j + seed,
        x = ((j - (n - 1) * 0.5) * (length - 9)) / n;
      const hang = group(p, x, 65, 0, -1.17 + 0.15 * Math.sin(t));
      rod(hang, steel, 0, 2, 0, 0.5, 4);
      coat(hang, 0, -3, 0, swatches[t % swatches.length], 30 + ((t * 7) % 21));
    }
    shadow(p, 0, 0, length, 41);
  }
  function mannequin(p, x, z, c, skirt = false) {
    const g = group(p, x, 0, z);
    rod(g, black, 0, 1, 0, 10, 1.8);
    for (const s of [-1, 1]) {
      rod(g, ivory, s * 4, 21, 0, 3, 39);
      box(g, 0x30292a, s * 4, 3, 2, 6, 4, 12);
      if (!skirt) box(g, 0x3b3739, s * 4, 23, 0, 7, 38, 9);
    }
    if (skirt) add(g, coatGeo, 0x342e31, 0, 29, 0, 11, 24, 7);
    rod(g, ivory, 0, 62, 0, 3, 13);
    oval(g, ivory, 0, 72, 0, 5.4, 7.3, 5.3);
    coat(g, 0, 59, 0, c, 26);
    box(g, 0x5f5146, 0, 42, 0, 20, 2, 8.5);
    shadow(g, 0, 0, 40, 32);
  }
  function bag(p, x, y, z, col) {
    box(p, col, x, y + 5.3, z, 15, 10.5, 6.5);
    add(p, new T.TorusGeometry(5.3, 0.67, 5, 18), col, x, y + 10, z);
    box(p, 0xdabe8d, x, y + 8, z + 3.5, 2.5, 1.5, 1);
  }
  function sofa(p) {
    for (let i = 0; i < 4; i++) box(p, black, -33 + 22 * i, 9, 23, 21, 16, 26);
    box(p, 0x332d2c, 0, 21, 35, 92, 22, 8).rotation.x = 0.17;
    for (const x of [-44, 44]) box(p, black, x, 14, 22, 6, 22, 35);
    rod(p, 0x695341, 3, 8, -17, 13, 15);
    rod(p, 0x312f32, 3, 16, -17, 21, 2);
    box(p, ivory, 0, 18, -18, 15, 1.3, 11).rotation.y = 0.3;
    shadow(p, 0, 5, 130, 110);
  }
  for (const {
    kind,
    rect: [left, top, w, d],
    label,
  } of m.forbidden) {
    const x = left + w / 2,
      z = top + d / 2;
    const g = group(fixed, x, 0, z);
    if (kind !== 'rail') shadow(g, 0, 0, w, d);
    switch (kind) {
      case 'screen': {
        const matte = tiled();
        matte.repeat.set(1.4, 0.84);
        box(g, new T.MeshStandardMaterial({ map: matte }), 0, 50, -10, w, 100, 13);
        print(g, fashionPanel(), -43, 49, -2.5, 61, 90);
        print(g, signage('ANNA  ABIGAL', '#fffff2', null, 86), 48, 84, -2.5, 76, 16);
        mannequin(g, 8, 12, 0x704937);
        rail(group(g, 51, 0, 12), 57, 2);
        break;
      }
      case 'window': {
        box(g, cream, -w / 2 + 7, 57, 20, 14, 114, 13);
        box(g, cream, w / 2 - 12, 57, 16, 24, 114, 21);
        box(g, glass, 0, 53, 26, w - 25, 105, 1.2);
        box(g, steel, 0, 1, 26, w - 9, 1.5, 2);
        for (const t of [-61, 61]) rod(g, chrome, t, 54, 26, 0.62, 107);
        for (let i = 0; i < 3; i++)
          box(g, [0xcd987c, ivory, 0xb7ad90][i], -121 + i * 32, 21, 6, 25, 42, 24);
        mannequin(g, 50, 9, 0x897e73, true);
        rail(group(g, -53, 0, -15), 114, 1);
        print(g, signage('ANNA   ABIGAL', '#ffffffe0', null, 60), 70, 49, 27.5, 124, 21);
        break;
      }
      case 'rail': {
        const length = Math.max(w, d),
          vertical = d > w;
        const slots = length > 150 ? 2 : 1;
        if (vertical) g.rotation.y = left > 340 ? -Math.PI / 2 : Math.PI / 2;
        for (let i = 0; i < slots; i++) {
          const pos = ((i - (slots - 1) / 2) * length) / slots;
          rail(group(g, pos, 0, 0), length / slots - 14, (left + top + i) % 11);
        }
        break;
      }
      case 'fitting':
        for (const t of [-1, 1]) {
          box(g, 0x5e534c, t * 32, 45, 20, 54, 89, 5);
          box(g, 0xab9582, t * 32, 45, 25, 48, 85, 1);
          for (let i = -2; i <= 2; i++) box(g, 0xc0a995, t * 32 + 8 * i, 45, 26, 3, 85, 2);
          box(g, ivory, t * 65, 55, 0, 6, 110, d);
        }
        box(g, ivory, 0, 47, 0, 7, 94, d - 4);
        box(g, ivory, 0, 102, 22, w, 20, 8);
        print(g, signage('F I T T I N G', '#4a3a2b', null, 76), 0, 102, 27, 84, 15);
        break;
      case 'shoes':
        print(g, signage('A N N A   A B I G A L', '#544a40', null, 62), 0, 83, -21, 155, 33);
        box(g, chrome, 0, 10, 0, w, 20, 25);
        box(g, ivory, 0, 21, 0, w + 1, 2, 28);
        bag(g, -61, 22, 0, 0x917662);
        bag(g, -40, 22, 0, black);
        for (let j = 0; j < 5; j++)
          for (const off of [0, 7]) {
            const col = swatches[j * 2 + 1];
            oval(g, col, -22 + j * 20 + off, 24, 2, 3.2, 2.2, 7);
            box(g, col, -22 + j * 20 + off, 25, -2, 6, 6, 6);
          }
        break;
      case 'mirror':
        box(g, 0x3d3835, 0, 57, 0, w, 114, d);
        box(g, chrome, 0, 56, d / 2, 30, 106, 2);
        for (let i = 0; i < 3; i++) box(g, steel, 0, 25 + 26 * i, d / 2, 31, 1, 6);
        break;
      case 'showcase':
        box(g, black, 0, 6, 0, w, 11, d);
        box(g, glass, 0, 23, 0, w, 24, d);
        for (const t of [-1, 1])
          for (const u of [-1, 1]) rod(g, steel, t * (w / 2 - 1), 20, u * (d / 2 - 1), 0.64, 27);
        box(g, ivory, 0, 29, 0, w - 2, 1, d - 2);
        bag(g, 8, 30, 0, black);
        break;
      case 'display':
        mannequin(g, 9, 0, 0xe8dbc5);
        box(g, 0xbda990, -12, 20, 0, 19, 40, 18);
        bag(g, -12, 40, 0, black);
        break;
      case 'sofa':
        sofa(g);
        break;
      case 'plant':
        rod(g, 0x755440, 0, 9, 0, 11, 18);
        for (let i = 0; i < 9; i++) {
          const stem = group(g, 0, 13, 0, i * 2.4);
          const h = 33 + (i % 4) * 7;
          rod(stem, 0x644832, 0, h * 0.5, 0, 0.7, h);
          oval(stem, 0x405137, 8, h, 0, 14, 2, 3.8).rotation.z = 0.6;
        }
        break;
      case 'wall':
        box(g, cream, 0, 56, 0, w, 112, d);
        break;
      default:
        box(g, 0xb37448, 0, 12, 0, w, 24, d);
        print(g, signage(label, '#fff', null, 68), 0, 14, d / 2 + 1, w, 18);
    }
  }

  const open = plain(0x21d3a6),
    closed = plain(0xc8bfb4);
  for (const edge of m.edges) {
    const [a, b] = [m.points[edge.a].xy, m.points[edge.b].xy];
    const dx = b[0] - a[0],
      dz = b[1] - a[1],
      len = Math.hypot(dx, dz);
    const route = group(fixed, a[0], 0.8, a[1], -Math.atan2(dz, dx));
    if (edge.enabled) box(route, open, len / 2, 0, 0, len, 0.6, 3.5);
    else for (let i = 5; i < len; i += 17) box(route, closed, i, 0, 0, 10, 0.6, 2);
  }
  for (const [
    id,
    {
      xy: [x, z],
      name,
    },
  ] of Object.entries(m.points)) {
    const active = m.edges.some((e) => e.enabled && (id === e.a || id === e.b));
    rod(fixed, active ? open : closed, x, 1.3, z, 13, 1);
    rod(fixed, plain(ink), x, 2, z, 9, 1);
    const map = signage(
      id + '   ' + name,
      active ? '#fff' : '#efeae4',
      active ? '#036a5e' : '#5b5553',
      92,
    );
    const sprite = new T.Sprite(
      new T.SpriteMaterial({ map, depthTest: false, transparent: true, depthWrite: false }),
    );
    sprite.renderOrder = 8;
    sprite.scale.set(115, 22, 1);
    sprite.position.set(x + (id === 'S0' ? 72 : id === 'S1' ? -6 : 0), id === 'S0' ? 29 : 52, z);
    labels.add(sprite);
  }
  // Schematic articulated figure. It indicates state, not a digital twin.
  const unitWhite = 0xeef6f8,
    joint = 0x1e282d;
  const legs = [],
    arms = [];
  shadow(robot, 0, 0, 43, 35);
  for (const side of [-1, 1]) {
    const leg = group(robot, side * 4.8, 29, 0);
    legs.push(leg);
    oval(leg, unitWhite, 0, -6, 0, 3.6, 7, 3.8);
    oval(leg, joint, 0, -13, 0, 2.9, 3, 3);
    oval(leg, unitWhite, 0, -19, 0, 3, 6, 3.2);
    box(leg, joint, 0, -25, 1.6, 6.9, 3.5, 11.7);
    const arm = group(robot, side * 10.4, 44.5, 0);
    arms.push(arm);
    arm.rotation.z = side * 0.14;
    oval(arm, unitWhite, 0, -3, 0, 3.3, 6, 3.6);
    oval(arm, joint, 0, -9, 0, 2.7, 3, 2.7);
    oval(arm, unitWhite, 0, -14, 1, 2.8, 5.6, 3);
    oval(arm, joint, 0, -20, 2, 2.5, 3.5, 2.6);
  }
  oval(robot, joint, 0, 31, 0, 8.2, 5.2, 6.5);
  oval(robot, unitWhite, 0, 40, 0, 10, 10.4, 7.3);
  rod(robot, joint, 0, 51, 0, 3.5, 6);
  oval(robot, unitWhite, 0, 57, 0, 7.9, 7.8, 7);
  oval(robot, joint, 0, 57, 3, 7.2, 5.9, 5.5);
  for (const side of [-1, 1]) oval(robot, open, side * 2.9, 57, 8, 1, 1.9, 0.7);
  box(robot, open, 0, 43, 7, 7, 1.8, 1);
  box(barrier, 0xdf6931, 0, 12, 0, 29, 22, 6);
  box(barrier, ivory, 0, 13, 0, 30, 5, 6.2);
  for (const x of [-10, 10]) box(barrier, black, x, 1, 0, 5, 2, 14);
  // Batch static garments and furniture by primitive to keep orbiting responsive.
  fixed.updateMatrixWorld(true);
  for (const geo of [unit, ball, pin, coatGeo]) {
    const parts = [];
    fixed.traverse((o) => {
      if (
        o.geometry === geo &&
        o.material.isMeshStandardMaterial &&
        !o.material.transparent &&
        !o.material.map
      )
        parts.push(o);
    });
    if (!parts.length) continue;
    const batch = new T.InstancedMesh(
      geo,
      new T.MeshStandardMaterial({ roughness: 0.71, metalness: 0.055 }),
      parts.length,
    );
    parts.forEach((o, i) => {
      batch.setMatrixAt(i, o.matrixWorld);
      batch.setColorAt(i, o.material.color);
      o.removeFromParent();
    });
    fixed.add(batch);
  }
  return { robot, barrier, legs, arms, front, ceiling, labels };
}

const presets = {
  overview: [[235, 665, 765], [332, 6, 232], 39],
  entrance: [[77, 85, 680], [304, 62, 357], 58],
  aisle: [[254, 69, 368], [308, 43, 142], 68],
  lounge: [[450, 65, 320], [525, 39, 74], 61],
  accessories: [[248, 54, 177], [287, 38, 27], 59],
};
export function mount(canvas, layout) {
  const renderer = new T.WebGLRenderer({
    canvas,
    antialias: true,
    alpha: false,
    preserveDrawingBuffer: true,
  });
  const scene = new T.Scene();
  scene.background = new T.Color(0xe7e9e5);
  const camera = new T.PerspectiveCamera(40, 1, 1, 3000);
  const controls = new T.OrbitControls(camera, canvas);
  controls.enablePan = false;
  controls.minDistance = 55;
  controls.maxDistance = 1550;
  controls.maxPolarAngle = 1.61;
  controls.minPolarAngle = 0.015;
  const sky = new T.HemisphereLight(0xfff6ec, 0xaaa39c, 1.98);
  const sun = new T.DirectionalLight(0xfff2db, 1.68);
  sun.position.set(280, 640, 540);
  const fill = new T.DirectionalLight(0xe6f2ff, 0.84);
  fill.position.set(-420, 380, -220);
  scene.add(sky, sun, fill);
  const model = build(scene, layout);
  let mode = 'overview',
    last = null,
    raf = 0,
    finished = false,
    arrival = 0,
    startTime = 0,
    origin,
    target,
    following = true;
  const draw = () => {
    if (!finished && canvas.clientWidth > 0) renderer.render(scene, camera);
  };
  function follow() {
    const p = model.robot.position;
    const a = model.robot.rotation.y,
      rx = Math.sin(a),
      rz = Math.cos(a);
    camera.position.set(p.x - rx * 38, 78, p.z - rz * 38);
    controls.target.set(p.x + rx * 114, 31, p.z + rz * 114);
    controls.update();
  }
  function preset(name) {
    if (name === 'plan') return;
    mode = name;
    following = true;
    canvas.dataset.view = name;
    model.front.visible = mode === 'entrance';
    model.ceiling.visible = mode !== 'overview';
    model.labels.visible = mode === 'overview';
    if (mode === 'follow') {
      camera.fov = 74;
      follow();
    } else {
      const [p, t, fov] = presets[name];
      camera.fov = fov;
      camera.position.set(...p);
      controls.target.set(...t);
      if (name === 'overview' && camera.aspect < 1.45)
        camera.position
          .sub(controls.target)
          .multiplyScalar(1.45 / camera.aspect)
          .add(controls.target);
      controls.update();
    }
    camera.updateProjectionMatrix();
    draw();
  }
  function resize() {
    const w = canvas.clientWidth,
      h = canvas.clientHeight;
    if (!w || !h) return;
    renderer.setPixelRatio(Math.max(1.4, Math.min(2, window.devicePixelRatio || 1)));
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    if (following) preset(mode);
    else {
      camera.updateProjectionMatrix();
      draw();
    }
  }
  function frame(now) {
    if (finished) return;
    const progress = arrival ? Math.min(1, Math.max(0, (now - startTime) / arrival)) : 1;
    model.robot.position.lerpVectors(origin, target, progress);
    const swing = Math.sin(progress * tau) * 0.31 * (progress < 1 ? 1 : 0);
    model.legs.forEach((v, i) => {
      v.rotation.x = i ? swing : -swing;
      model.arms[i].rotation.x = -v.rotation.x;
    });
    if (mode === 'follow' && following) follow();
    canvas.dataset.pose = [model.robot.position.x, model.robot.position.z].join(',');
    canvas.dataset.halted = String(model.barrier.visible);
    draw();
    if (progress < 1) raf = requestAnimationFrame(frame);
  }
  function update(s) {
    const [x, z] = s.pose.xy,
      next = s.nav?.path[0] || s.pending;
    const [tx, tz] = layout.points[next || (s.pose.node === 'S1' ? 'S0' : 'S1')].xy;
    target = new T.Vector3(x, 0, z);
    origin = model.robot.position.clone();
    const distance = target.distanceTo(origin);
    if (next || !last || !s.sid) model.robot.rotation.y = Math.atan2(tx - x, tz - z);
    model.barrier.visible = s.locks.includes('obstacle');
    const ratio = Math.min(1, 52 / (Math.hypot(tx - x, tz - z) || 1));
    model.barrier.position.set(x + (tx - x) * ratio, 0, z + (tz - z) * ratio);
    model.barrier.rotation.y = model.robot.rotation.y;
    arrival =
      last &&
      distance > 0 &&
      distance < 53 &&
      last.phase === 'moving' &&
      s.phase === 'moving' &&
      (target.x === origin.x || target.z === origin.z)
        ? 380
        : 0;
    startTime = performance.now();
    if (raf) cancelAnimationFrame(raf);
    frame(startTime);
    last = s;
  }
  controls.addEventListener('change', draw);
  controls.addEventListener('start', () => {
    following = false;
  });
  const observer = new ResizeObserver(resize);
  observer.observe(canvas);
  resize();
  preset('overview');
  return {
    update,
    preset,
    dispose() {
      finished = true;
      observer.disconnect();
      cancelAnimationFrame(raf);
      controls.dispose();
      scene.traverse((o) => {
        o.geometry?.dispose();
        o.material?.map?.dispose();
        o.material?.dispose();
        if (o.isInstancedMesh) o.dispose();
      });
      renderer.dispose();
    },
  };
}
