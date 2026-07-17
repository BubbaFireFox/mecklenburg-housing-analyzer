import { Panel } from "@/components/Panel";
import TrendChart from "@/components/TrendChart";
import AccumulationChart from "@/components/AccumulationChart";
import TurnoverSection from "@/components/TurnoverSection";

// Charts tab (handoff §5): Recharts trend views — price/sqft over time, sales volume, velocity, and
// buyer/seller accumulation flow (handoff §4a), plus the aggregate turnover forecast + tenure
// distribution. All aggregate; the one chart that references owners (accumulation) keeps names
// masked. Turnover is a per-ZIP rate, never a per-person move prediction (C3).
export default function ChartsTab() {
  return (
    <div className="grid gap-6">
      <TurnoverSection />
      <Panel title="Price per sqft over time">
        <TrendChart metric="price_per_sqft" />
      </Panel>
      <Panel title="Sales volume over time">
        <TrendChart metric="sales_volume" />
      </Panel>
      <Panel title="Sales velocity (period-over-period change)">
        <TrendChart metric="velocity" />
      </Panel>
      <Panel title="Buyer / seller accumulation flow">
        <AccumulationChart />
      </Panel>
    </div>
  );
}
