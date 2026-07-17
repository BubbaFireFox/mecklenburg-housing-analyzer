import { redirect } from "next/navigation";

// The dashboard opens on the Map tab. Three tabs total: /map, /tables, /charts.
export default function Home() {
  redirect("/map");
}
