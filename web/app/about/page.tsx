import type { Metadata } from "next";
import Link from "next/link";

import { PlainFrame, Title } from "@/components/Frame";
import { StartOver } from "@/components/StartOver";
import demo from "@/data/demo.json";

export const metadata: Metadata = { title: "About this project" };

export default function Page() {
  const example = demo.cases[3];
  return (
    <PlainFrame back="Back to sign in">
      <div className="about" style={{ maxWidth: "45rem", margin: "0 auto" }}>
        <Title>About this project</Title>
        <p>
          Ledgerline is a demo bank you can try from both sides: as a customer, and as the staff who keep
          it safe. The people, businesses and money are made up.
        </p>
        <h2>Things to try</h2>
        <ol className="tour">
          <li>
            <h3>Send money</h3>
            <p>Sign in as any customer and pay another one. Then sign in as them to see it arrive.</p>
          </li>
          <li>
            <h3>Get a payment held</h3>
            <p>
              Send $2,000.00 or more to someone else and it waits for approval. Sign in as June Park to approve or
              block it, then see what happened to the money.
            </p>
          </li>
          <li>
            <h3>Add your own customer</h3>
            <p>
              On the <Link href="/">sign-in page</Link>, choose “Add or remove”. New customers start with
              $1,000.00 and can open a savings account.
            </p>
          </li>
          <li>
            <h3>Review a suspicious account</h3>
            <p>
              Sign in as June Park and open{" "}
              <Link href={`/staff/case/?account=${example.account_id}`}>{example.holder}</Link>. Watch
              the money move on the map, then decide what to do.
            </p>
          </li>
          <li>
            <h3>Check a statement</h3>
            <p>
              The <Link href="/staff/statements/">statement check</Link> compares our records with our
              partner bank&apos;s and lists anything that doesn&apos;t match.
            </p>
          </li>
          <li>
            <h3>Ask the assistant</h3>
            <p>
              Ask the <Link href="/staff/assistant/">AI assistant</Link> about a business account or payment, in
              plain English.
            </p>
          </li>
        </ol>
        <p>
          The staff side uses IBM&apos;s synthetic payments dataset.{" "}
          <a href="https://github.com/taimoor789/ledgerline">Source code on GitHub</a>
        </p>
        <StartOver />
      </div>
    </PlainFrame>
  );
}
