import type { CSSProperties } from "react";
import { SectionTitle } from "../ui";
import css from "../ui/tokens.css?raw";

/** The tokens' names, in the order of tokens.css (light block: it has all). */
const names = [...css.split("@media")[0].matchAll(/^\s+--([\w-]+):/gm)].map((m) => m[1]);
const starting = (prefix: string) => names.filter((n) => n.startsWith(prefix));
const OTHER = /^(font|weight|leading|space|radius|z|shadow)-|^cover-(shadow|w)$/;
const colors = names.filter((n) => !OTHER.test(n));
const v = (name: string) => `var(--${name})`;

function Row({ name, style, children }: { name: string; style?: CSSProperties; children?: string }) {
  return (
    <div className="gallery-token">
      <code>--{name}</code>
      <span style={style}>{children}</span>
    </div>
  );
}

export function Tokens() {
  return (
    <>
      <SectionTitle as="h2" size="lg">
        Colours
      </SectionTitle>
      <div className="gallery-swatches">
        {colors.map((n) => (
          <div key={n}>
            <div className="gallery-swatch">
              <div style={{ background: v(n) }} />
            </div>
            <code>--{n}</code>
          </div>
        ))}
      </div>
      <SectionTitle as="h2" size="lg">
        Type
      </SectionTitle>
      {starting("font-size-").map((n) => (
        <Row key={n} name={n} style={{ fontSize: v(n) }}>
          The Strange Case of Dr. Jekyll
        </Row>
      ))}
      {starting("weight-").map((n) => (
        <Row key={n} name={n} style={{ fontWeight: v(n) }}>
          The Strange Case of Dr. Jekyll
        </Row>
      ))}
      <SectionTitle as="h2" size="lg">
        Space
      </SectionTitle>
      {starting("space-").map((n) => (
        <Row key={n} name={n} style={{ width: v(n), height: v("space-6"), background: v("accent") }} />
      ))}
      <SectionTitle as="h2" size="lg">
        Corners and shadows
      </SectionTitle>
      <div className="gallery-boxes">
        {starting("radius-").map((n) => (
          <div key={n} style={{ borderRadius: v(n) }}>
            <code>--{n}</code>
          </div>
        ))}
        {["cover-shadow", ...starting("shadow-")].map((n) => (
          <div key={n} style={{ boxShadow: v(n) }}>
            <code>--{n}</code>
          </div>
        ))}
      </div>
    </>
  );
}
