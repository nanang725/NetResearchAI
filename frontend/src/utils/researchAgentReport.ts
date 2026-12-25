import { marked } from "marked";

export type ResearchAgentReportLoadState =
  | "idle"
  | "loading"
  | "loaded"
  | "unavailable"
  | "error";

export interface ResearchAgentReportLoadSnapshot<TReport> {
  state: ResearchAgentReportLoadState;
  report: TReport | null;
  error: string;
  requestIssued: boolean;
}

interface LoadResearchAgentReportOptions<TReport> {
  reportAvailable: boolean;
  fetchReport: () => Promise<TReport>;
  formatError: (cause: unknown) => string;
  onStateChange?: (
    snapshot: ResearchAgentReportLoadSnapshot<TReport>,
  ) => void;
}

/**
 * Loads a persisted report only when the run detail explicitly says it is
 * available. Request failures remain distinct from an unavailable report.
 */
export async function loadResearchAgentReport<TReport>(
  options: LoadResearchAgentReportOptions<TReport>,
): Promise<ResearchAgentReportLoadSnapshot<TReport>> {
  const publish = (
    snapshot: ResearchAgentReportLoadSnapshot<TReport>,
  ): ResearchAgentReportLoadSnapshot<TReport> => {
    options.onStateChange?.(snapshot);
    return snapshot;
  };

  if (!options.reportAvailable) {
    return publish({
      state: "unavailable",
      report: null,
      error: "",
      requestIssued: false,
    });
  }

  publish({
    state: "loading",
    report: null,
    error: "",
    requestIssued: true,
  });

  try {
    const report = await options.fetchReport();
    return publish({
      state: "loaded",
      report,
      error: "",
      requestIssued: true,
    });
  } catch (cause) {
    return publish({
      state: "error",
      report: null,
      error: options.formatError(cause),
      requestIssued: true,
    });
  }
}

export function renderResearchReportMarkdown(content: string): string {
  return content
    ? marked(content, { async: false })
    : "";
}

interface ReportSourceIdentity {
  source_type?: string;
  paper_id?: number | null;
  arxiv_id?: string | null;
}

export function countIncludedReportPapers(
  sources: ReportSourceIdentity[],
): number | null {
  if (!sources.length) return 0;
  const identities = sources.map((source) => {
    if (
      source.source_type === "local_full_text"
      && typeof source.paper_id === "number"
    ) {
      return `paper:${source.paper_id}`;
    }
    if (source.arxiv_id) return `arxiv:${source.arxiv_id}`;
    return null;
  });
  if (identities.some((identity) => identity === null)) return null;
  return new Set(identities).size;
}
