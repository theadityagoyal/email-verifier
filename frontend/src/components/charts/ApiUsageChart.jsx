import {
  BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip, Legend, ResponsiveContainer,
} from 'recharts';
import { useTheme } from '@/styles/theme'

export default function ApiUsageChart({chartData}) {
  const theme = useTheme()
  return (
    <ResponsiveContainer width="100%" height={280}>
      <BarChart data={chartData} margin={{ top: 10, right: 20, left: 0, bottom: 5 }}>
        <CartesianGrid strokeDasharray="3 3" stroke="var(--muted)" />
        <XAxis dataKey="date" tick={{ fill: 'var(--foreground)', fontSize: 11 }} />
        <YAxis tick={{ fill: 'var(--foreground)', fontSize: 11 }} allowDecimals={false} />
        <Tooltip
          contentStyle={{
            background: 'var(--background)',
            border: '1px solid var(--muted)',
            borderRadius: 8,
            padding: '8px 12px',
          }}
          labelStyle={{ color: 'var(--foreground)', fontSize: '0.875rem' }}
        />
        <Legend
          verticalAlign="top"
          height={36}
          wrapperStyle={{ display: 'flex', justifyContent: 'center', marginTop: '-10px' }}
        />
        <Bar dataKey="verify" name="Verify" fill={theme.primary} radius={4} />
        <Bar dataKey="bulk" name="Bulk" fill={theme.accent} radius={4} />
      </BarChart>
    </ResponsiveContainer>
  )
}
