/** Every shared part in every variant, on one page: open `/gallery.html` on
 * the dev server (from the hub: `http://<worktree>.localhost:7000/gallery.html`).
 * It isn't in the built app. The guard test fails when a part from `ui/` is
 * missing here, so add new parts and variants as you make them. */
import { useState, type ReactNode } from "react";
import {
  Button,
  ButtonLink,
  Card,
  Checkbox,
  Chip,
  CloseButton,
  CoverCheck,
  DropArea,
  EmptyState,
  ErrorText,
  FilePicker,
  HiddenFileInput,
  Hint,
  IconButton,
  IconLink,
  Menu,
  MenuItem,
  MenuLabel,
  MenuSeparator,
  Modal,
  ModalHeader,
  NavItem,
  Notice,
  NumberField,
  PageHeader,
  Popover,
  ProgressBar,
  ProgressRing,
  Radio,
  RowButton,
  SearchField,
  SectionHeader,
  SectionTitle,
  SegmentedControl,
  Select,
  SelectMenu,
  Slider,
  LevelTag,
  StatusDot,
  Switch,
  TaskProgress,
  TextArea,
  TextButton,
  TextInput,
  useDropdown,
} from "../ui";
import * as icons from "../ui/icons";
import { Tokens } from "./Tokens";
import "./gallery.css";

const { IconSearch, PlayGlyph } = icons;
const VARIANTS = ["primary", "secondary", "danger", "destructive", "ghost", "link", "quiet", "play"] as const;
const noop = () => {};

function Part({ name, children }: { name: string; children: ReactNode }) {
  return (
    <section className="gallery-part" aria-label={name}>
      <SectionTitle size="label">{name}</SectionTitle>
      <div className="gallery-part-body">{children}</div>
    </section>
  );
}

function MenuDemo() {
  const menu = useDropdown();
  return (
    <div ref={menu.wrapRef as never} className="gallery-anchor">
      <Button {...menu.triggerProps}>Open menu</Button>
      {menu.open && (
        <Menu label="Example" className="gallery-popover" onClose={menu.close}>
          <MenuLabel>Sort by</MenuLabel>
          <MenuItem checked onSelect={noop}>Title</MenuItem>
          <MenuItem checked={false} onSelect={noop}>Author</MenuItem>
          <MenuSeparator />
          <MenuItem icon={<IconSearch />} description="A second, muted line" onSelect={noop}>With a description</MenuItem>
          <MenuItem trailing="12 min" current onSelect={noop}>Current chapter</MenuItem>
          <MenuItem danger onSelect={noop}>Delete</MenuItem>
        </Menu>
      )}
    </div>
  );
}

/** Two groups: a line between them, as in the library's sort. */
function SelectMenuDemo({ size }: { size?: "sm" }) {
  const [value, setValue] = useState("recent");
  return (
    <SelectMenu
      size={size}
      label={size ? "Small sort" : "Sort"}
      options={[[["recent", "Recently added"]], [["title", "By title"], ["author", "By author"]]]}
      value={value}
      onChange={setValue}
    />
  );
}

/** A long list: `search` puts a field on top (Enter picks the first match);
 * `anchor` + `align` place it fixed next to its button, above it when
 * there is more room there (Settings' Add language). */
function SearchMenuDemo() {
  const [query, setQuery] = useState("");
  const menu = useDropdown({ onOpenChange: () => setQuery("") });
  const all = ["Dutch", "English", "French", "German", "Italian", "Japanese", "Portuguese", "Spanish"];
  const shown = all.filter((l) => l.toLowerCase().includes(query.trim().toLowerCase()));
  return (
    <div ref={menu.wrapRef as never} className="gallery-anchor">
      <Button ref={menu.triggerRef} {...menu.triggerProps}>Menu with search, anchored</Button>
      {menu.open && (
        <Menu
          label="Languages"
          className="gallery-search-menu"
          onClose={menu.close}
          anchor={menu.triggerRef}
          align="end"
          search={{ value: query, onChange: setQuery, placeholder: "Search languages" }}
        >
          {shown.length === 0 && <EmptyState>No language matches</EmptyState>}
          {shown.map((l) => (
            <MenuItem key={l} onSelect={() => menu.close()}>
              {l}
            </MenuItem>
          ))}
        </Menu>
      )}
    </div>
  );
}

function PopoverDemo() {
  const pop = useDropdown();
  return (
    <div ref={pop.wrapRef as never} className="gallery-anchor">
      <Button {...pop.triggerProps}>Open popover</Button>
      {pop.open && (
        <Popover label="Example" className="gallery-popover" onClose={pop.close}>
          <Hint>Anything can go in here.</Hint>
        </Popover>
      )}
    </div>
  );
}

function Parts() {
  const [on, setOn] = useState(true);
  const [level, setLevel] = useState(40);
  const [text, setText] = useState("");
  const [period, setPeriod] = useState<"week" | "month" | "year">("week");
  const [number, setNumber] = useState<number | null>(8);
  const [dialog, setDialog] = useState(false);
  const periods = [["week", "Week"], ["month", "Month"], ["year", "Year"]] as const;
  return (
    <>
      <SectionTitle as="h2" size="lg">Atoms</SectionTitle>
      <Part name="Button: variants">
        {VARIANTS.map((v) => <Button key={v} variant={v}>{v}</Button>)}
        <span className="gallery-inverse"><Button variant="inverse">inverse, on a toast</Button></span>
        <Button disabled>disabled</Button>
        <Button variant="primary" disabled>primary disabled</Button>
      </Part>
      <Part name="Button: sizes, pill, floating; ButtonLink">
        <Button size="sm">sm</Button>
        <Button>md</Button>
        <Button size="lg">lg</Button>
        <Button pill>pill</Button>
        <Button variant="play" pill floating>floating</Button>
        <ButtonLink href="#link">ButtonLink</ButtonLink>
      </Part>
      <Part name="IconButton, IconLink, CloseButton">
        {(["xs", "sm", "md", "lg"] as const).map((s) => <IconButton key={s} size={s} label={s}><IconSearch /></IconButton>)}
        <IconButton label="active" active><IconSearch /></IconButton>
        <IconButton label="quiet" variant="quiet"><IconSearch /></IconButton>
        <span className="gallery-cover"><IconButton label="overlay" variant="overlay"><IconSearch /></IconButton></span>
        <IconButton label="play" variant="play" size="lg"><PlayGlyph /></IconButton>
        <IconLink label="link" href="#link"><IconSearch /></IconLink>
        <CloseButton onClick={noop} />
      </Part>
      <Part name="TextButton, RowButton, NavItem">
        <TextButton>A clickable title</TextButton>
        <TextButton muted>Muted</TextButton>
        <div className="gallery-column">
          <RowButton highlight className="gallery-row">Row with a hover</RowButton>
          <RowButton active className="gallery-row">Active row</RowButton>
          <NavItem icon={<IconSearch />} selected>Selected place</NavItem>
          <NavItem icon={<IconSearch />} badge={3} aria-label="Another place, 3 waiting">Another place</NavItem>
        </div>
      </Part>
      <Part name="Chip">
        <Chip selected count={5}>All</Chip>
        <Chip selected={false} count={2}>In progress</Chip>
        <Chip dashed>New collection</Chip>
        <Chip multiple selected count={3}>Not started</Chip>
        <Chip multiple empty selected={false} count={0}>Finished</Chip>
        <Chip opens>Collections</Chip>
      </Part>
      <Part name="SelectMenu">
        <SelectMenuDemo />
        <SelectMenuDemo size="sm" />
      </Part>

      <Part name="TextInput, Select, TextArea">
        <TextInput placeholder="md" aria-label="md" />
        <TextInput size="sm" placeholder="sm" aria-label="sm" />
        <TextInput defaultValue="wrong" aria-invalid aria-label="invalid" />
        <Select aria-label="select"><option>Recently added</option><option>Title</option></Select>
        <Select size="sm" aria-label="small select"><option>Small</option></Select>
        <Select variant="quiet" aria-label="quiet select"><option>1.0×</option></Select>
        <TextArea placeholder="Several lines" aria-label="text area" rows={2} />
      </Part>
      <Part name="Switch, Checkbox, Radio, CoverCheck, FilePicker, HiddenFileInput">
        <Switch label="switch" checked={on} onChange={setOn} />
        <Switch label="disabled" checked={false} disabled onChange={noop} />
        <Checkbox aria-label="checkbox" checked={on} onChange={setOn} />
        <Checkbox aria-label="some" checked={false} indeterminate onChange={noop} />
        <Radio name="gallery" aria-label="one" defaultChecked />
        <Radio name="gallery" aria-label="two" />
        <span className="gallery-cover"><CoverCheck as="checkbox" checked={on} onChange={() => setOn(!on)} aria-label="cover" /></span>
        <FilePicker aria-label="file">Choose files</FilePicker>
        <HiddenFileInput aria-label="hidden file" />
      </Part>
      <Part name="Slider">
        <Slider className="gallery-slider" label="hover knob" min={0} max={100} value={level} onChange={setLevel} />
        <Slider className="gallery-slider" knob="always" label="always knob" min={0} max={100} value={level} onChange={setLevel} />
      </Part>
      <Part name="ProgressBar (xs, sm, md, busy), ProgressRing">
        <div className="gallery-column">
          <ProgressBar value={level} label="xs" />
          <ProgressBar value={level} size="sm" label="sm" />
          <ProgressBar value={level} size="md" label="md" />
          <ProgressBar value={level} tone="current" label="current" />
          <ProgressBar value={null} size="md" label="busy" />
        </div>
        <ProgressRing fraction={level / 100} />
        <ProgressRing fraction={1} doneCheck />
      </Part>
      <Part name="SectionTitle">
        <div className="gallery-column">
          <SectionTitle size="lg">lg: a shelf</SectionTitle>
          <SectionTitle size="md" count={3}>md: a section</SectionTitle>
          <SectionTitle size="md" count={3} folded={!on} onToggle={() => setOn(!on)}>md: one that folds</SectionTitle>
          <SectionTitle>sm: a card</SectionTitle>
          <SectionTitle size="label">label: a list in a dialog</SectionTitle>
        </div>
      </Part>
      <Part name="Hint, ErrorText, StatusDot">
        <div className="gallery-column">
          <Hint>Help under a setting.</Hint>
          <Hint size="md">Help that stands alone.</Hint>
          <ErrorText role="note">Why it failed.</ErrorText>
        </div>
        {(["ok", "busy", "error", "off"] as const).map((t) => (
          <Hint as="span" key={t} className="gallery-status"><StatusDot tone={t} /> {t}</Hint>
        ))}
      </Part>
      <Part name="LevelTag">
        {([1, 2, 3, 4, 5] as const).map((step) => (
          <LevelTag key={step} step={step}>N{6 - step}</LevelTag>
        ))}
      </Part>

      <SectionTitle as="h2" size="lg">Molecules</SectionTitle>
      <Part name="SegmentedControl">
        <SegmentedControl label="md" value={period} options={periods} onChange={setPeriod} />
        <SegmentedControl label="sm" size="sm" value={period} options={periods} onChange={setPeriod} />
      </Part>
      <Part name="SearchField, NumberField">
        <SearchField label="Search" value={text} onChange={setText} />
        <NumberField id="gallery-number" value={number} unit="GB" min={0} max={64} ariaLabel="number" onCommit={setNumber} />
      </Part>
      <Part name="Menu, MenuItem, MenuLabel, MenuSeparator, Popover, Modal">
        <MenuDemo />
        <SearchMenuDemo />
        <PopoverDemo />
        <Button onClick={() => setDialog(true)}>Open dialog</Button>
        {dialog && (
          <Modal title="A dialog" onClose={() => setDialog(false)}>
            <div className="gallery-dialog">
              <Hint size="md">Escape, the ✕ and a click beside it all close it.</Hint>
              <Button variant="primary" size="lg" onClick={() => setDialog(false)}>Done</Button>
            </div>
          </Modal>
        )}
      </Part>
      <Part name="ModalHeader">
        <div className="gallery-column"><ModalHeader title="A docked panel" onClose={noop} /></div>
      </Part>
      <Part name="PageHeader, SectionHeader">
        <div className="gallery-wide">
          <PageHeader title="Library"><Button>A tool</Button></PageHeader>
          <SectionHeader title="Completed" count={3} action={<Button size="sm">Clear</Button>} />
        </div>
      </Part>
      <Part name="Card, Card rows">
        <Card className="gallery-column">Things that belong together.</Card>
        <Card as="ul" rows className="gallery-list">
          <li className="gallery-row">One</li>
          <li className="gallery-row">Two</li>
          <li className="gallery-row">Three</li>
        </Card>
      </Part>
      <Part name="Notice">
        <div className="gallery-wide">
          <Notice status="error" onDismiss={noop}>Kokoro — not answering</Notice>
          <Notice status="busy" onDismiss={noop}>Preparing is paused: the graphics card is full.</Notice>
          <Notice action={<Button size="sm">Keep this book</Button>}>This book is deleted when you close it.</Notice>
        </div>
      </Part>
      <Part name="DropArea">
        <div className="gallery-wide">
          <DropArea onFiles={noop}>Drop books here or <FilePicker variant="link">choose files</FilePicker></DropArea>
          <DropArea center onFiles={noop}>Drop the book here<FilePicker>Choose a file…</FilePicker></DropArea>
        </div>
      </Part>
      <Part name="EmptyState">
        <div className="gallery-wide">
          <EmptyState>No exports yet.</EmptyState>
          <EmptyState title="Nothing in the queue" action={<Button size="sm">Choose books</Button>}>Choose books to prepare them for listening.</EmptyState>
          <EmptyState center title="Couldn’t open this book" action={<Button variant="primary">Try again</Button>}>The file is missing.</EmptyState>
        </div>
      </Part>
      <Part name="TaskProgress">
        <div className="gallery-wide">
          <TaskProgress fraction={level / 100} label="Putting chapters together" rateLabel="4.3× real time" etaS={90} onCancel={noop} />
        </div>
      </Part>

      <SectionTitle as="h2" size="lg">Icons</SectionTitle>
      <div className="gallery-icons">
        {Object.entries(icons)
          .filter(([name, Icon]) => typeof Icon === "function" && name !== "Icon")
          .map(([name, Icon]) => {
            const Glyph = Icon as (props: object) => ReactNode;
            return (
              <div key={name}>
                <Glyph />
                <code>{name}</code>
              </div>
            );
          })}
      </div>
    </>
  );
}

const TABS = [["parts", "Parts"], ["tokens", "Tokens"]] as const;

export function Gallery() {
  const [tab, setTab] = useState<"parts" | "tokens">("parts");
  return (
    <main className="gallery">
      <PageHeader title="Kotoba parts">
        <SegmentedControl kind="tabs" label="Show" value={tab} options={TABS} onChange={setTab} />
      </PageHeader>
      <Hint size="md" className="gallery-intro">
        Everything the app is built from. It follows your system’s light or dark theme. Change a part or a token and it
        changes here and all over the app.
      </Hint>
      {tab === "parts" ? <Parts /> : <Tokens />}
    </main>
  );
}
