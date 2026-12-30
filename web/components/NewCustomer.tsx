"use client";

import { useRouter } from "next/navigation";
import { useRef, useState } from "react";

import { addCustomer, ApiError, type CustomerKind } from "@/lib/api";
import { useBank } from "@/lib/bank";
import { Problem, Slow, Title } from "./Frame";

export function NewCustomer() {
  const router = useRouter();
  const { open, refresh } = useBank();
  const [name, setName] = useState("");
  const [kind, setKind] = useState<CustomerKind>("personal");
  const [missing, setMissing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const field = useRef<HTMLInputElement>(null);
  const key = useRef<{ for: string; key: string } | null>(null);

  const submit = async () => {
    if (!name.trim()) {
      setMissing(true);
      field.current?.focus();
      return;
    }
    // The same customer keeps the same key, so trying again after a lost reply can't add two.
    const what = `${kind}:${name.trim()}`;
    if (key.current?.for !== what) key.current = { for: what, key: crypto.randomUUID() };
    setBusy(true);
    setProblem(null);
    try {
      const { token } = await open();
      const made = await addCustomer(token, key.current.key, name.trim(), kind);
      await refresh();
      router.push(`/accounts/?customer=${made.customer_id}`);
    } catch (e) {
      // Nothing came back, so it may have worked: keep the key.
      if (!(e instanceof ApiError && e.code === "offline")) key.current = null;
      setProblem(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  };

  return (
    <div className="narrow" style={{ margin: "0 auto" }}>
      <Title>Add a customer</Title>
      <p className="soft" style={{ marginTop: ".35rem" }}>
        They start with $1,000.00 of practice money.
      </p>
      {problem && <Problem>{problem}</Problem>}
      <form
        className="panel"
        style={{ marginTop: "1.25rem" }}
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <div className="field">
          <label htmlFor="name">Name</label>
          <input
            ref={field}
            type="text"
            id="name"
            maxLength={40}
            autoComplete="off"
            value={name}
            aria-invalid={missing || undefined}
            aria-describedby={missing ? "name-error" : undefined}
            onChange={(e) => {
              setName(e.target.value);
              setMissing(false);
            }}
          />
          {missing && (
            <span className="err" id="name-error">
              Enter a name.
            </span>
          )}
        </div>
        <fieldset className="field">
          <legend>Type of customer</legend>
          {(["personal", "business"] as const).map((k) => (
            <label key={k} className="pick">
              <input type="radio" name="kind" checked={kind === k} onChange={() => setKind(k)} />
              {k === "personal" ? "Personal" : "Business"}
            </label>
          ))}
        </fieldset>
        <button className="btn main" disabled={busy}>
          {busy ? "Adding" : "Add customer"}
        </button>
        {busy && <Slow>The bank is waking up. This saves as soon as it&apos;s ready.</Slow>}
      </form>
    </div>
  );
}
