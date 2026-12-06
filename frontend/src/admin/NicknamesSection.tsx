import { type FormEvent, useCallback, useEffect, useState } from "react";

import { api, ApiError, type Alias, type AliasKind } from "../api/ApiClient";
import { kindLabel } from "./nicknamesFormat";

/**
 * The distributor's own words for his shops and products ("parle" for "Parle-G Carton"). The agent understands a
 * nickname as well as Tally's name; what it passes on to the order is always Tally's exact name. The target is picked
 * from the names Tally holds right now, so a nickname can never point at a name that does not exist.
 */
export function NicknamesSection() {
  const [aliases, setAliases] = useState<Alias[]>([]);
  const [kind, setKind] = useState<AliasKind>("shop");
  const [targets, setTargets] = useState<string[]>([]);
  const [target, setTarget] = useState("");
  const [alias, setAlias] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const loadAliases = useCallback(async () => {
    try {
      setAliases(await api.listAliases());
    } catch (failure) {
      setError(failure instanceof ApiError ? failure.message : "Could not load the nicknames.");
    }
  }, []);

  useEffect(() => {
    void loadAliases();
  }, [loadAliases]);

  // The names to pick from change with the kind (Tally is asked; if it is off, the admin is told and can retry).
  useEffect(() => {
    let current = true;
    setTargets([]);
    setTarget("");
    api
      .listAliasTargets(kind)
      .then((names) => {
        if (current) {
          setTargets(names);
          setTarget(names[0] ?? "");
        }
      })
      .catch((failure: unknown) => {
        if (current) {
          setError(failure instanceof ApiError ? failure.message : "Could not load the names from Tally.");
        }
      });
    return () => {
      current = false;
    };
  }, [kind]);

  async function add(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.addAlias(kind, alias.trim(), target);
      setAlias("");
      await loadAliases();
    } catch (failure) {
      setError(failure instanceof ApiError ? failure.message : "Could not add the nickname.");
    } finally {
      setBusy(false);
    }
  }

  async function remove(id: string) {
    setError(null);
    try {
      await api.removeAlias(id);
      await loadAliases();
    } catch (failure) {
      setError(failure instanceof ApiError ? failure.message : "Could not remove the nickname.");
    }
  }

  return (
    <section className="card" aria-labelledby="nicknames-heading">
      <h2 id="nicknames-heading">Nicknames</h2>
      <p className="hint">
        Teach the agent your own words for a shop or a product. The order always carries Tally's exact name.
      </p>
      <form className="edit-form" onSubmit={(event) => void add(event)}>
        <label className="field">
          <span>For a</span>
          <select value={kind} onChange={(event) => setKind(event.target.value as AliasKind)}>
            <option value="shop">shop</option>
            <option value="product">product</option>
          </select>
        </label>
        <label className="field">
          <span>Tally name</span>
          <select value={target} onChange={(event) => setTarget(event.target.value)} disabled={targets.length === 0}>
            {targets.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>Nickname, as people say it</span>
          <input value={alias} onChange={(event) => setAlias(event.target.value)} maxLength={100} required />
        </label>
        <button type="submit" className="primary-button" disabled={busy || !target || alias.trim() === ""}>
          {busy ? "Adding…" : "Add nickname"}
        </button>
      </form>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {aliases.length === 0 ? (
        <p className="empty">No nicknames yet.</p>
      ) : (
        <ul className="people">
          {aliases.map((item) => (
            <li key={item.id}>
              <span>
                “{item.alias}” → {item.target} <span className="hint">({kindLabel(item.kind)})</span>
              </span>
              <button type="button" className="link-button" onClick={() => void remove(item.id)}>
                Remove
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
