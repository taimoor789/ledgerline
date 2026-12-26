"use client";

import { useEffect, useState } from "react";

export function Busy({ children }: { children: string }) {
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    const t = setTimeout(() => setSlow(true), 8000);
    return () => clearTimeout(t);
  }, []);
  return (
    <div className="sheet busy" role="status">
      <p>
        {children}
        {slow && " The server sleeps when nobody is using it, so the first request can take a while."}
      </p>
    </div>
  );
}

export function Failed({ children }: { children: React.ReactNode }) {
  return (
    <div className="sheet error" role="alert">
      <p>{children}</p>
    </div>
  );
}
