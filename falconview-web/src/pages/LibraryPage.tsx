/** Library pages dispatcher (`/library/{faces,plates,classify,chat}`). */
import { ChatSection } from "@/features/library/ChatSection";
import { ClassifySection } from "@/features/library/ClassifySection";
import { FacesSection } from "@/features/library/FacesSection";
import { PlatesSection } from "@/features/library/PlatesSection";

export default function LibraryPage({ section }: { section: string }) {
  switch (section) {
    case "faces":
      return <FacesSection />;
    case "plates":
      return <PlatesSection />;
    case "classify":
      return <ClassifySection />;
    case "chat":
      return <ChatSection />;
    default:
      return <FacesSection />;
  }
}
