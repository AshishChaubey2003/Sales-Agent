import { NotAvailable } from "../components/ui";
import { PageHeader } from "../components/ui";

export function Knowledge() {
  return (
    <>
      <PageHeader title="Knowledge base" subtitle="Documents and answers the assistant can use." />
      <div className="content pull">
        <NotAvailable
          title="Not available yet"
          why="The backend has no knowledge-base or document API, so there is nothing real to list, upload or edit. This page does not show sample data."
          missing={["Endpoints to upload, list, update and delete knowledge documents per workspace", "A retrieval index the assistant reads from, with tenant isolation", "A permission code that controls who may manage knowledge"]}
        />
      </div>
    </>
  );
}
