// App shell: sample (default) -> import -> run investigation.

import { useEffect, useState } from "react";
import { GitFork } from "lucide-react";
import { fetchSample } from "./api";
import SampleView, { type Sample } from "./SampleView";
import ImportView from "./ImportView";
import RunView from "./RunView";
import type { RunCreated } from "./types";

export default function App() {
  const [sample, setSample] = useState<Sample | null>(null);
  const [failed, setFailed] = useState(false);
  const [view, setView] = useState<"sample" | "import" | "run">("sample");
  const [run, setRun] = useState<RunCreated | null>(null);

  useEffect(() => {
    fetchSample<Sample>()
      .then(setSample)
      .catch(() => setFailed(true));
  }, []);

  return (
    <>
      <header>
        <div>
          <b>
            <GitFork size={26} /> RowFlow
          </b>
          <span>Local workspace</span>
        </div>
      </header>
      {failed && (
        <main role="status">
          Start the local API on port 8000.{" "}
          <button onClick={() => window.location.reload()}>Retry</button>
        </main>
      )}
      {!failed && !sample && <main role="status">Checking sample payments…</main>}
      {!failed && sample && view === "sample" && (
        <SampleView data={sample} onImport={() => setView("import")} />
      )}
      {!failed && sample && view === "import" && (
        <ImportView
          onBack={() => setView("sample")}
          onDone={(created) => {
            setRun(created);
            setView("run");
          }}
        />
      )}
      {!failed && run && view === "run" && (
        <RunView run={run} onReset={() => setView("import")} />
      )}
    </>
  );
}
