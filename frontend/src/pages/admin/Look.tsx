// Admin -> Look and reading: the covers, the palette, the inside previews and the search links.
import { useQueryClient } from "@tanstack/react-query";
import type { Settings } from "../../api";
import { PaletteTiles } from "../../components/PalettePicker";
import { Hint, NumberSetting, reg, Toggle, useSettings, type SaveSettings } from "../../components/SettingControls";
import { t } from "../../i18n";
import { PALETTES, setInstancePalette, type Palette } from "../../theme";
import SearchLinksEditor from "./SearchLinks";

/** the instance's colour palette (everyone without a choice of their own; also the sign-in page). */
function DefaultPalette({ s, save }: { s: Settings; save: SaveSettings }) {
  const qc = useQueryClient();
  const e = reg("default_palette");
  const value = (PALETTES.some((p) => p.id === s.default_palette) ? s.default_palette : "paper") as Palette;
  return (
    <div id={e.id} className="toggle-row toggle-row-block">
      <div>
        <div className="strong">{e.label}</div>
        <Hint text={e.hint} />
      </div>
      <PaletteTiles
        value={value}
        label={e.label}
        onChange={async (p) => {
          // shown once saved (a user's own choice still wins on their device); a failed save changes nothing
          if (!(await save({ default_palette: p }))) return;
          setInstancePalette(p);
          qc.invalidateQueries({ queryKey: ["auth"] });
        }}
      />
    </div>
  );
}

export default function LookSection() {
  const qc = useQueryClient();
  const { settings: s, save } = useSettings();
  if (!s) return <div className="page-loading" />;
  return (
    <div className="settings">
      <section className="panel" id="display">
        <div className="panel-title">{t("Display")}</div>
        <NumberSetting
          {...reg("cover_scale")}
          value={s.cover_scale}
          suffix="%"
          onSave={async (v) => {
            await save({ cover_scale: v });
            qc.invalidateQueries({ queryKey: ["auth"] });
          }}
        />
        <DefaultPalette s={s} save={save} />
        <Toggle
          {...reg("allow_spoilers")}
          checked={s.allow_spoilers}
          onChange={async (v) => {
            await save({ allow_spoilers: v });
            qc.invalidateQueries({ queryKey: ["comic"] });
            qc.invalidateQueries({ queryKey: ["series-detail"] });
          }}
        />
      </section>
      <SearchLinksEditor />
    </div>
  );
}
