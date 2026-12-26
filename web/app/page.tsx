import { Ask } from "@/components/Ask";

export default function Page() {
  return (
    <>
      <h1>Ask the ledger a question</h1>
      <p className="lead">
        An AI model turns your question into a database query. The query is checked, run with
        read-only access, and shown with the answer so you can judge it yourself.
      </p>
      <Ask />
    </>
  );
}
