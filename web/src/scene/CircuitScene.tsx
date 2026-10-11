import { Canvas, useFrame, useThree, type ThreeEvent } from "@react-three/fiber";
import { ContactShadows, Environment, Float, Grid, Html, Lightformer, OrbitControls } from "@react-three/drei";
import { createContext, forwardRef, useContext, useEffect, useImperativeHandle, useMemo, useRef, useState, type MutableRefObject, type ReactNode } from "react";
import * as THREE from "three";
import type { OrbitControls as OrbitControlsImpl } from "three-stdlib";
import type { Scene, SceneComponent, SceneNode } from "../api";
import { fmt, valueWithUnit } from "../api";
import {
  buildGeometry, pointAt, segmentLengths, voltageColor,
  type ComponentGeom, type Geometry, type V3,
} from "./geometry";

export type Hover = { kind: "node"; node: SceneNode } | { kind: "comp"; comp: SceneComponent } | null;

export interface ViewOptions {
  landscape: boolean;
  labels: boolean;
  flow: boolean;
  autoRotate: boolean;
}

export interface SceneHandle {
  resetView: () => void;
}

interface Props {
  scene: Scene;
  other?: Scene | null; // "after" scene for the before/after slider
  mix?: number;
  options: ViewOptions;
  suspects?: string[];
  onHover: (h: Hover) => void;
  onUserInteract?: () => void;
}

const WIRE_R = 0.042;
const X_AXIS = new THREE.Vector3(1, 0, 0);
const Y_AXIS = new THREE.Vector3(0, 1, 0);
const ACCENT = "#6366f1";
const SUSPECT = "#ef4444";

// Labels are drei <Html> elements portaled into our own overlay div. By default they are
// appended inside the canvas wrapper that React also manages, which made the first label
// vanish and could crash React with a removeChild error.
const LabelLayer = createContext<MutableRefObject<HTMLElement> | null>(null);

function Label({ position, children }: { position: V3; children: ReactNode }) {
  const layer = useContext(LabelLayer);
  if (!layer) return null;
  return (
    <Html position={position} center portal={layer} zIndexRange={[10, 0]} style={{ pointerEvents: "none" }}>
      {children}
    </Html>
  );
}

export const CircuitScene = forwardRef<SceneHandle, Props>(function CircuitScene(props, ref) {
  const controls = useRef<OrbitControlsImpl>(null);
  const layer = useRef<HTMLDivElement>(null);
  const [layerReady, setLayerReady] = useState(false);
  useEffect(() => { setLayerReady(true); }, []);
  useImperativeHandle(ref, () => ({ resetView: () => controls.current?.reset() }));
  return (
    <div className="scene-root">
    <Canvas camera={{ position: [0, 9, 12], fov: 38 }} dpr={[1, 2]} gl={{ antialias: true, alpha: true }}>
      <ambientLight intensity={0.55} />
      <directionalLight position={[5, 12, 8]} intensity={1.5} />
      <directionalLight position={[-7, 5, -5]} intensity={0.4} />
      {/* studio-style reflections without downloading an HDR */}
      <Environment resolution={256} frames={1}>
        <Lightformer intensity={2.2} position={[0, 8, 0]} rotation-x={Math.PI / 2} scale={[14, 14, 1]} />
        <Lightformer intensity={1.1} position={[-8, 3, 4]} rotation-y={Math.PI / 2} scale={[10, 4, 1]} />
        <Lightformer intensity={0.8} position={[8, 3, -4]} rotation-y={-Math.PI / 2} scale={[10, 4, 1]} />
      </Environment>
      <LabelLayer.Provider value={layerReady ? (layer as MutableRefObject<HTMLElement>) : null}>
        <Circuit {...props} />
      </LabelLayer.Provider>
      <OrbitControls
        ref={controls as any}
        makeDefault
        enableDamping
        dampingFactor={0.08}
        minDistance={4}
        maxDistance={34}
        maxPolarAngle={Math.PI * 0.49}
        autoRotate={props.options.autoRotate}
        autoRotateSpeed={0.5}
        onStart={props.onUserInteract}
      />
    </Canvas>
    <div ref={layer} className="label-layer" />
    </div>
  );
});

function Circuit({ scene, other, mix = 0, options, suspects = [], onHover }: Props) {
  // Animate the voltage landscape in and out instead of snapping.
  const [heightScale, setHeightScale] = useState(options.landscape ? 1 : 0);
  useFrame((_, dt) => {
    const target = options.landscape ? 1 : 0;
    if (Math.abs(heightScale - target) > 0.001) {
      setHeightScale((h) => h + (target - h) * Math.min(1, dt * 5));
    }
  });

  const geo = useMemo(() => buildGeometry(scene, heightScale, other, mix), [scene, heightScale, other, mix]);
  useFitCamera(scene);
  const ys = geo.nodes.map((n) => n.point[1]);
  const midY = (Math.min(...ys) + Math.max(...ys)) / 2;
  const maxI = Math.max(1e-12, ...geo.components.map((c) => Math.abs(c.comp.current ?? 0)));
  const suspectSet = new Set(suspects.map((s) => s.toLowerCase()));
  const floor = geo.floorY - midY;

  return (
    <>
      <Float speed={1.1} rotationIntensity={0.05} floatIntensity={0.3} floatingRange={[-0.1, 0.1]}>
        <group position={[0, -midY, 0]}>
          {geo.nodes.map((n) => (
            <NodeView key={n.node.name} n={n} geo={geo} showLabel={options.labels} onHover={onHover} />
          ))}
          {geo.components.map((c) => (
            <ComponentView
              key={c.comp.ref}
              g={c}
              showLabel={options.labels}
              suspect={suspectSet.has(c.comp.ref.toLowerCase())}
              onHover={onHover}
            />
          ))}
          {options.flow &&
            geo.components.map((c) =>
              c.path.length > 1 && c.comp.current && Math.abs(c.comp.current) > maxI * 1e-4 ? (
                <Particles key={c.comp.ref} path={c.path} current={c.comp.current} maxI={maxI} />
              ) : null,
            )}
        </group>
      </Float>
      <ContactShadows position={[0, floor + 0.01, 0]} opacity={0.32} scale={24} blur={2.6} far={10} color="#1e293b" />
      <Grid
        position={[0, floor, 0]}
        infiniteGrid
        cellSize={0.5}
        cellThickness={0.6}
        cellColor="#e2e6ec"
        sectionSize={2.5}
        sectionThickness={1}
        sectionColor="#cdd3dd"
        fadeDistance={30}
        fadeStrength={1.6}
      />
    </>
  );
}

/** Frame a newly loaded circuit: back the camera off until the whole board fits the view,
 *  from a three-quarter angle, and make that the "Reset view" pose. */
function useFitCamera(scene: Scene) {
  const { camera, size, controls } = useThree() as any;
  useEffect(() => {
    if (!size.width || !size.height) return; // canvas not laid out yet
    const geo = buildGeometry(scene, 1);
    let r = 0;
    for (const n of geo.nodes) r = Math.max(r, Math.hypot(n.point[0], n.point[2]), Math.abs(n.point[1]) + 1);
    for (const c of geo.components) r = Math.max(r, Math.hypot(c.center[0], c.center[2]) + 0.5);
    const cam = camera as THREE.PerspectiveCamera;
    const vfov = (cam.fov * Math.PI) / 180;
    const hfov = 2 * Math.atan(Math.tan(vfov / 2) * (size.width / size.height));
    const dist = ((r + 1.2) / Math.sin(Math.min(vfov, hfov) / 2)) * 0.8;
    if (!isFinite(dist) || dist <= 0) return;
    const dir = new THREE.Vector3(0.18, 0.6, 0.78).normalize();
    cam.position.copy(dir.multiplyScalar(dist));
    cam.lookAt(0, 0, 0);
    if (controls) {
      controls.target.set(0, 0, 0);
      controls.update();
      controls.saveState();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scene, controls, size.width > 0 && size.height > 0]);
}

// ---------------------------------------------------------------- nodes and wires

function NodeView({ n, geo, showLabel, onHover }: { n: Geometry["nodes"][number]; geo: Geometry; showLabel: boolean; onHover: (h: Hover) => void }) {
  const [hover, setHover] = useState(false);
  const color = voltageColor(n.node.voltage, geo.vMin, geo.vMax);
  const handlers = {
    onPointerOver: (e: ThreeEvent<PointerEvent>) => {
      e.stopPropagation();
      setHover(true);
      onHover({ kind: "node", node: n.node });
    },
    onPointerOut: () => {
      setHover(false);
      onHover(null);
    },
  };
  const r = hover ? WIRE_R * 1.5 : WIRE_R;
  const joints = useMemo(() => {
    const seen = new Map<string, V3>();
    for (const [a, b] of n.wires) for (const p of [a, b]) seen.set(p.map((v) => v.toFixed(3)).join(","), p);
    return [...seen.values()];
  }, [n.wires]);
  const h = n.point[1];
  return (
    <group>
      {n.wires.map(([a, b], i) => (
        <Segment key={i} a={a} b={b} radius={r} color={color} glow={hover} {...handlers} />
      ))}
      {joints.map((p, i) => (
        <mesh key={`j${i}`} position={p}>
          <sphereGeometry args={[r, 12, 12]} />
          <WireMaterial color={color} glow={hover} />
        </mesh>
      ))}
      <mesh position={n.point} {...handlers}>
        <sphereGeometry args={[hover ? 0.15 : 0.1, 24, 24]} />
        <meshPhysicalMaterial color="#ffffff" emissive={color} emissiveIntensity={0.25} roughness={0.2} clearcoat={1} />
      </mesh>
      <mesh position={n.point}>
        <torusGeometry args={[hover ? 0.17 : 0.12, 0.022, 10, 32]} />
        <meshStandardMaterial color={color} />
      </mesh>
      {/* drop line to the 0 V level shows how high this node sits */}
      {Math.abs(h) > 0.08 && <DropLine from={n.point} color={color} />}
      {n.node.ground && <GroundSymbol at={n.point} />}
      {showLabel && (
        <Label position={[n.point[0], n.point[1] + 0.42, n.point[2]]}>
          <div className="chip">
            <span className="dot" style={{ background: color }} />
            <b>{n.node.label}</b> {fmt(n.node.voltage, "V")}
          </div>
        </Label>
      )}
    </group>
  );
}

function DropLine({ from, color }: { from: V3; color: string }) {
  const geom = useMemo(() => {
    const g = new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(...from), new THREE.Vector3(from[0], 0, from[2])]);
    return g;
  }, [from]);
  const line = useMemo(() => {
    const l = new THREE.Line(geom, new THREE.LineDashedMaterial({ color, dashSize: 0.12, gapSize: 0.09, transparent: true, opacity: 0.7 }));
    l.computeLineDistances();
    return l;
  }, [geom, color]);
  return (
    <group>
      <primitive object={line} />
      <mesh position={[from[0], 0, from[2]]} rotation-x={-Math.PI / 2}>
        <ringGeometry args={[0.05, 0.085, 24]} />
        <meshBasicMaterial color={color} transparent opacity={0.7} side={THREE.DoubleSide} />
      </mesh>
    </group>
  );
}

function GroundSymbol({ at }: { at: V3 }) {
  return (
    <group position={[at[0], at[1] - 0.16, at[2]]}>
      {[0.34, 0.23, 0.12].map((w, i) => (
        <mesh key={i} position={[0, -i * 0.08, 0]}>
          <boxGeometry args={[w, 0.03, w * 0.32]} />
          <meshStandardMaterial color="#64748b" metalness={0.4} roughness={0.4} />
        </mesh>
      ))}
    </group>
  );
}

function WireMaterial({ color, glow = false }: { color: string; glow?: boolean }) {
  return (
    <meshPhysicalMaterial
      color={color} emissive={color} emissiveIntensity={glow ? 0.45 : 0.08}
      roughness={0.32} metalness={0.15} clearcoat={0.8} clearcoatRoughness={0.25}
    />
  );
}

function Segment({ a, b, radius, color, glow, ...handlers }: {
  a: V3; b: V3; radius: number; color: string; glow?: boolean;
  onPointerOver?: (e: ThreeEvent<PointerEvent>) => void; onPointerOut?: () => void;
}) {
  const { position, quaternion, length } = useMemo(() => {
    const va = new THREE.Vector3(...a);
    const vb = new THREE.Vector3(...b);
    const d = vb.clone().sub(va);
    const length = d.length() || 1e-6;
    return {
      position: va.add(vb).multiplyScalar(0.5),
      quaternion: new THREE.Quaternion().setFromUnitVectors(Y_AXIS, d.normalize()),
      length,
    };
  }, [a, b]);
  return (
    <mesh position={position} quaternion={quaternion} {...handlers}>
      <cylinderGeometry args={[radius, radius, length, 12]} />
      <WireMaterial color={color} glow={glow} />
    </mesh>
  );
}

// ---------------------------------------------------------------- components

const BAND_COLORS = ["#1f1f1f", "#7b4a2a", "#d62d20", "#f2711c", "#fbbd08", "#21ba45", "#2185d0", "#8e44ad", "#8c8c8c", "#f4f4f4"];

function resistorBands(value: string): string[] {
  const m = value.match(/^([\d.]+(?:e[+-]?\d+)?)(meg|[kmunpg])?/i);
  const black = [BAND_COLORS[0], BAND_COLORS[0], BAND_COLORS[0]];
  if (!m) return black;
  const scale: Record<string, number> = { meg: 1e6, k: 1e3, g: 1e9, m: 1e-3, u: 1e-6, n: 1e-9, p: 1e-12 };
  const ohms = parseFloat(m[1]) * (m[2] ? scale[m[2].toLowerCase()] : 1);
  if (!(ohms > 0)) return black;
  let exp = Math.floor(Math.log10(ohms)) - 1;
  let digits = Math.round(ohms / 10 ** exp);
  if (digits >= 100) { digits = Math.round(digits / 10); exp += 1; }
  return [BAND_COLORS[Math.floor(digits / 10)] ?? "#111", BAND_COLORS[digits % 10] ?? "#111", BAND_COLORS[Math.max(0, Math.min(9, exp))]];
}

type Mat = (color: string, extra?: Record<string, unknown>) => ReactNode;

function ComponentView({ g, showLabel, suspect, onHover }: { g: ComponentGeom; showLabel: boolean; suspect: boolean; onHover: (h: Hover) => void }) {
  const [hover, setHover] = useState(false);
  const pulse = useRef<THREE.Group>(null);
  const c = g.comp;
  const handlers = {
    onPointerOver: (e: ThreeEvent<PointerEvent>) => {
      e.stopPropagation();
      setHover(true);
      onHover({ kind: "comp", comp: c });
    },
    onPointerOut: () => {
      setHover(false);
      onHover(null);
    },
  };

  // body frame: x axis from terminal a (nodes[0] side) to b (nodes[1] side)
  const frame = useMemo(() => {
    const va = new THREE.Vector3(...g.a);
    const vb = new THREE.Vector3(...g.b);
    const d = vb.clone().sub(va);
    const length = d.length();
    const q = length > 1e-6 ? new THREE.Quaternion().setFromUnitVectors(X_AXIS, d.normalize()) : new THREE.Quaternion();
    return { q, length };
  }, [g.a, g.b]);

  useFrame(({ clock }) => {
    if (!pulse.current) return;
    pulse.current.scale.setScalar(suspect ? 1 + 0.08 * Math.sin(clock.elapsedTime * 5) : hover ? 1.06 : 1);
  });

  const glow = suspect ? SUSPECT : hover ? ACCENT : "#000000";
  const glowI = suspect ? 0.85 : hover ? 0.28 : 0;
  const mat: Mat = (color, extra = {}) => (
    <meshPhysicalMaterial color={color} emissive={glow} emissiveIntensity={glowI} roughness={0.38} metalness={0.05} clearcoat={0.6} clearcoatRoughness={0.3} {...extra} />
  );
  const L = frame.length;
  const multi = c.nodes.length !== 2;

  return (
    <group>
      <group position={g.center} quaternion={multi ? undefined : frame.q}>
        <group ref={pulse} {...handlers}>
          {!multi && c.kind !== "C" && (
            <mesh rotation={[0, 0, Math.PI / 2]}>
              <cylinderGeometry args={[0.026, 0.026, L, 10]} />
              {mat("#cbd2dc", { metalness: 0.9, roughness: 0.25, clearcoat: 0 })}
            </mesh>
          )}
          {renderBody(c, L, mat)}
          {/* generous invisible hit area so thin parts are easy to hover */}
          <mesh visible={false}>
            <boxGeometry args={[Math.max(L, 0.9), 0.65, 0.65]} />
          </mesh>
        </group>
      </group>
      {showLabel && (
        <Label position={[g.center[0], g.center[1] + 0.62, g.center[2]]}>
          <div className={`chip chip-comp${suspect ? " chip-suspect" : ""}`}>
            {c.label && c.label !== valueWithUnit(c) ? <b>{c.label}</b> : null}
            {valueWithUnit(c)}
          </div>
        </Label>
      )}
    </group>
  );
}

const METAL = { metalness: 0.95, roughness: 0.22, clearcoat: 0 };

function renderBody(c: SceneComponent, L: number, mat: Mat) {
  const bodyLen = Math.min(0.78 * L, 0.95);
  switch (c.kind) {
    case "R": {
      const bands = resistorBands(c.value);
      const len = bodyLen * 0.72;
      return (
        <group rotation={[0, 0, Math.PI / 2]}>
          <mesh>
            <capsuleGeometry args={[0.125, len, 8, 20]} />
            {mat("#e7d3a8")}
          </mesh>
          {[...bands, "#c9a227"].map((col, i) => (
            <mesh key={i} position={[0, -len * 0.36 + i * len * 0.2 + (i === 3 ? len * 0.12 : 0), 0]}>
              <cylinderGeometry args={[0.131, 0.131, 0.05, 24]} />
              {mat(col, { clearcoat: 0.4 })}
            </mesh>
          ))}
        </group>
      );
    }
    case "C":
      // axial electrolytic: blue sleeve, light polarity stripe, aluminum ends
      return (
        <group>
          <mesh rotation={[0, 0, Math.PI / 2]}>
            <cylinderGeometry args={[0.026, 0.026, L, 10]} />
            {mat("#cbd2dc", METAL)}
          </mesh>
          <group rotation={[0, 0, Math.PI / 2]}>
            <mesh>
              <cylinderGeometry args={[0.21, 0.21, Math.min(bodyLen, 0.7), 32]} />
              {mat("#2563eb")}
            </mesh>
            <mesh position={[0, -Math.min(bodyLen, 0.7) * 0.3, 0]}>
              <cylinderGeometry args={[0.214, 0.214, Math.min(bodyLen, 0.7) * 0.18, 32]} />
              {mat("#c7d2fe")}
            </mesh>
            {[-1, 1].map((s) => (
              <mesh key={s} position={[0, (s * Math.min(bodyLen, 0.7)) / 2, 0]}>
                <cylinderGeometry args={[0.19, 0.19, 0.03, 32]} />
                {mat("#d1d5db", METAL)}
              </mesh>
            ))}
          </group>
        </group>
      );
    case "L":
      return (
        <group>
          <mesh rotation={[0, 0, Math.PI / 2]}>
            <cylinderGeometry args={[0.1, 0.1, bodyLen * 0.95, 20]} />
            {mat("#334155")}
          </mesh>
          {[-2, -1, 0, 1, 2].map((i) => (
            <mesh key={i} position={[i * bodyLen * 0.16, 0, 0]} rotation={[0, Math.PI / 2, 0]}>
              <torusGeometry args={[0.15, 0.035, 12, 32]} />
              {mat("#c2793f", { metalness: 0.85, roughness: 0.28, clearcoat: 0.5 })}
            </mesh>
          ))}
        </group>
      );
    case "V":
      if (c.kindName === "ammeter") {
        // a 0 V source inserted to measure a wire current: draw it as a small meter
        return (
          <group>
            <mesh rotation={[Math.PI / 2, 0, 0]}>
              <cylinderGeometry args={[0.2, 0.2, 0.12, 32]} />
              {mat("#f8fafc", { clearcoat: 1, roughness: 0.15 })}
            </mesh>
            <mesh rotation={[Math.PI / 2, 0, 0]}>
              <torusGeometry args={[0.2, 0.025, 10, 32]} />
              {mat("#6366f1")}
            </mesh>
            <Label position={[0, 0.02, 0]}><span className="pol">A</span></Label>
          </group>
        );
      }
      // battery: nodes[0] (the + terminal) is the -x end of the body frame
      return (
        <group rotation={[0, 0, Math.PI / 2]}>
          <mesh>
            <cylinderGeometry args={[0.25, 0.25, 0.64, 40]} />
            {mat("#1f2937")}
          </mesh>
          <mesh position={[0, 0.2, 0]}>
            <cylinderGeometry args={[0.253, 0.253, 0.24, 40]} />
            {mat("#d4a017", { metalness: 0.75, roughness: 0.3 })}
          </mesh>
          <mesh position={[0, 0.355, 0]}>
            <cylinderGeometry args={[0.08, 0.08, 0.07, 20]} />
            {mat("#e5e7eb", METAL)}
          </mesh>
          <mesh position={[0, -0.325, 0]}>
            <cylinderGeometry args={[0.2, 0.2, 0.02, 32]} />
            {mat("#e5e7eb", METAL)}
          </mesh>
          <Label position={[0.42, 0.22, 0]}><span className="pol">+</span></Label>
          <Label position={[0.42, -0.22, 0]}><span className="pol">−</span></Label>
        </group>
      );
    case "I":
      // glossy shell with the arrow inside: points from nodes[0] to nodes[1] (+x)
      return (
        <group>
          <mesh>
            <sphereGeometry args={[0.3, 40, 40]} />
            {mat("#ffffff", { transparent: true, opacity: 0.45, roughness: 0.05, clearcoat: 1 })}
          </mesh>
          <mesh rotation={[0, 0, -Math.PI / 2]} position={[-0.05, 0, 0]}>
            <cylinderGeometry args={[0.04, 0.04, 0.3, 16]} />
            {mat(ACCENT)}
          </mesh>
          <mesh rotation={[0, 0, -Math.PI / 2]} position={[0.15, 0, 0]}>
            <coneGeometry args={[0.1, 0.17, 24]} />
            {mat(ACCENT)}
          </mesh>
        </group>
      );
    case "D": {
      const led = c.value.toUpperCase().startsWith("LED");
      const lit = led && (c.current ?? 0) > 1e-4;
      if (led) {
        return (
          <group>
            <mesh rotation={[0, 0, -Math.PI / 2]}>
              <cylinderGeometry args={[0.17, 0.17, 0.22, 32]} />
              {/* no `transmission`: it renders invisible over the transparent canvas */}
              {lit
                ? <meshStandardMaterial color="#ff5a5a" emissive="#ff2a2a" emissiveIntensity={1.8} roughness={0.2} toneMapped={false} />
                : mat("#fca5a5", { transparent: true, opacity: 0.85 })}
            </mesh>
            <mesh position={[0.11, 0, 0]} rotation={[0, 0, -Math.PI / 2]}>
              <sphereGeometry args={[0.17, 32, 16, 0, Math.PI * 2, 0, Math.PI / 2]} />
              {lit
                ? <meshPhysicalMaterial color="#ff6b6b" emissive="#ff2a2a" emissiveIntensity={2.2} roughness={0.1} toneMapped={false} />
                : mat("#fca5a5", { transparent: true, opacity: 0.85 })}
            </mesh>
            {lit && <pointLight color="#ff4d4d" intensity={3} distance={3.5} />}
          </group>
        );
      }
      // axial diode: black glass body, silver band at the cathode (+x end)
      return (
        <group rotation={[0, 0, Math.PI / 2]}>
          <mesh>
            <capsuleGeometry args={[0.11, 0.3, 8, 20]} />
            {mat(c.value.toUpperCase().startsWith("DZ") ? "#7c2d12" : "#111827", { roughness: 0.15, clearcoat: 1 })}
          </mesh>
          <mesh position={[0, -0.13, 0]}>
            <cylinderGeometry args={[0.116, 0.116, 0.06, 24]} />
            {mat("#d1d5db", METAL)}
          </mesh>
        </group>
      );
    }
    case "E": case "G": case "F": case "H":
      return (
        <mesh rotation={[0, 0, Math.PI / 4]}>
          <octahedronGeometry args={[0.3]} />
          {mat("#8b5cf6", { roughness: 0.25, clearcoat: 1 })}
        </mesh>
      );
    case "X":
      // op-amp as a DIP-8 chip: black body, notch, silver pins
      return (
        <group>
          <mesh>
            <boxGeometry args={[0.95, 0.18, 0.62]} />
            {mat("#111827", { roughness: 0.55, clearcoat: 0.2 })}
          </mesh>
          <mesh position={[-0.475, 0.09, 0]} rotation={[0, 0, 0]}>
            <cylinderGeometry args={[0.07, 0.07, 0.02, 20, 1, false, 0, Math.PI]} />
            {mat("#374151")}
          </mesh>
          <mesh position={[-0.33, 0.095, -0.2]}>
            <cylinderGeometry args={[0.035, 0.035, 0.01, 16]} />
            {mat("#e5e7eb")}
          </mesh>
          {[-0.33, -0.11, 0.11, 0.33].flatMap((x) => [-1, 1].map((s) => (
            <mesh key={`${x}${s}`} position={[x, -0.04, s * 0.36]}>
              <boxGeometry args={[0.06, 0.04, 0.12]} />
              {mat("#d1d5db", METAL)}
            </mesh>
          )))}
        </group>
      );
    case "Q": case "M":
      // TO-92 package
      return (
        <group>
          <mesh>
            <cylinderGeometry args={[0.24, 0.24, 0.36, 32, 1, false, 0, Math.PI]} />
            {mat("#111827")}
          </mesh>
          <mesh position={[0, 0, 0]}>
            <boxGeometry args={[0.48, 0.36, 0.01]} />
            {mat("#1f2937")}
          </mesh>
        </group>
      );
    default:
      return (
        <mesh>
          <boxGeometry args={[0.5, 0.3, 0.3]} />
          {mat("#94a3b8")}
        </mesh>
      );
  }
}

// ---------------------------------------------------------------- current flow

function Particles({ path, current, maxI }: { path: V3[]; current: number; maxI: number }) {
  const N = 7;
  const refs = useRef<(THREE.Mesh | null)[]>([]);
  const { lengths, total } = useMemo(() => segmentLengths(path), [path]);
  // speed grows with |I| on a log scale so small currents still visibly move
  const rel = Math.log10(1 + (Math.abs(current) / maxI) * 99) / 2; // 0..1
  const speed = (0.25 + 1.4 * rel) / Math.max(total, 0.5);
  const dir = Math.sign(current);
  const phase = useRef(Math.random());
  useFrame((_, dt) => {
    phase.current = (phase.current + dt * speed * dir + 1) % 1;
    for (let i = 0; i < N; i++) {
      const m = refs.current[i];
      if (!m) continue;
      const t = (phase.current + i / N) % 1;
      const p = pointAt(path, lengths, total, t);
      m.position.set(p[0], p[1], p[2]);
    }
  });
  return (
    <group>
      {Array.from({ length: N }, (_, i) => (
        <mesh key={i} ref={(m) => { refs.current[i] = m; }}>
          <sphereGeometry args={[0.062, 14, 14]} />
          <meshStandardMaterial color="#818cf8" emissive={ACCENT} emissiveIntensity={1.4} toneMapped={false} />
        </mesh>
      ))}
    </group>
  );
}
