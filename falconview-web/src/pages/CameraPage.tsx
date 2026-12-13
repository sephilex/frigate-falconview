/** /live/:camera single-camera detail & playback view; route guard checked access. */
import { useParams } from "react-router-dom";
import { LiveWallView } from "@/features/live/LiveWallView";

export default function CameraPage() {
  const { camera = "" } = useParams();
  return <LiveWallView soloCamera={camera} />;
}
