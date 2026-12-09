import java.io.BufferedReader;
import java.io.FileReader;
import java.io.IOException;
import java.util.ArrayList;
import java.util.List;

/**
 * Independent supervisory analysis of simulated telemetry.
 *
 * Java's role in this platform is host-side supervision: a second,
 * independently written validator that can cross-check the Rust guard
 * and the Go aggregator. Column indexes and bounds come from the
 * generated Fields class, so this file cannot drift from the schema.
 */
public final class TelemetryReport {
    public long rows;
    public long corrupt;
    public long faultRows;
    public long nonNominalRows;
    public double maxAccel;
    public double tempMin = Double.POSITIVE_INFINITY;
    public double tempMax = Double.NEGATIVE_INFINITY;
    public double tempMean;
    public final List<String> firstErrors = new ArrayList<>();

    public static TelemetryReport analyse(String path) throws IOException {
        TelemetryReport r = new TelemetryReport();
        try (BufferedReader in = new BufferedReader(new FileReader(path))) {
            String header = in.readLine();
            if (header == null) throw new IOException("empty_file");
            if (!header.trim().equals(Fields.HEADER)) {
                r.corrupt++;
                r.firstErrors.add("header_mismatch");
                return r;
            }
            String line;
            double tempSum = 0;
            while ((line = in.readLine()) != null) {
                if (line.isBlank()) continue;
                String[] f = line.split(",", -1);
                if (f.length != Fields.FIELD_COUNT) {
                    r.corrupt++;
                    if (r.firstErrors.size() < 10) r.firstErrors.add("field_count");
                    continue;
                }
                if (!validate(f, r)) continue;
                r.rows++;
                double temp = Double.parseDouble(f[Fields.TEMP_C]);
                tempSum += temp;
                r.tempMin = Math.min(r.tempMin, temp);
                r.tempMax = Math.max(r.tempMax, temp);
                double ax = Double.parseDouble(f[Fields.ACCEL_X]);
                double ay = Double.parseDouble(f[Fields.ACCEL_Y]);
                double az = Double.parseDouble(f[Fields.ACCEL_Z]);
                r.maxAccel = Math.max(r.maxAccel, Math.sqrt(ax * ax + ay * ay + az * az));
                if (Long.parseLong(f[Fields.FAULTS]) != 0) r.faultRows++;
                if (Long.parseLong(f[Fields.SYS_STATE]) != 1) r.nonNominalRows++;
            }
            r.tempMean = r.rows == 0 ? 0 : tempSum / r.rows;
            if (r.rows == 0) {
                r.tempMin = 0;
                r.tempMax = 0;
            }
        }
        return r;
    }

    /** Range/finiteness validation driven by generated bounds. */
    private static boolean validate(String[] f, TelemetryReport r) {
        for (int i = 0; i < Fields.FLOAT_BOUND_NAMES.length; i++) {
            String name = Fields.FLOAT_BOUND_NAMES[i];
            double[] b = Fields.FLOAT_BOUNDS[i];
            int idx = (int) b[0];
            double v;
            try {
                v = Double.parseDouble(f[idx]);
            } catch (NumberFormatException e) {
                r.corrupt++;
                if (r.firstErrors.size() < 10) r.firstErrors.add(name + ":not_numeric");
                return false;
            }
            if (!Double.isFinite(v) || v < b[1] || v > b[2]) {
                r.corrupt++;
                if (r.firstErrors.size() < 10) r.firstErrors.add(name + ":out_of_range");
                return false;
            }
        }
        for (int i = 0; i < Fields.INT_BOUND_NAMES.length; i++) {
            String name = Fields.INT_BOUND_NAMES[i];
            double[] b = Fields.INT_BOUNDS[i];
            int idx = (int) b[0];
            long v;
            try {
                v = Long.parseLong(f[idx]);
            } catch (NumberFormatException e) {
                r.corrupt++;
                if (r.firstErrors.size() < 10) r.firstErrors.add(name + ":not_integer");
                return false;
            }
            if (v < (long) b[1] || v > (long) b[2]) {
                r.corrupt++;
                if (r.firstErrors.size() < 10) r.firstErrors.add(name + ":out_of_range");
                return false;
            }
        }
        return true;
    }

    public String toJson() {
        StringBuilder sb = new StringBuilder();
        sb.append("{\"command\":\"java-report\",\"schema\":\"").append(Fields.SCHEMA_VERSION)
          .append("\",\"rows\":").append(rows)
          .append(",\"corrupt_rows\":").append(corrupt)
          .append(",\"fault_rows\":").append(faultRows)
          .append(",\"non_nominal_rows\":").append(nonNominalRows)
          .append(String.format(",\"max_accel_mps2\":%.6f", maxAccel))
          .append(String.format(",\"temp_c\":{\"min\":%.4f,\"max\":%.4f,\"mean\":%.4f}",
                  tempMin, tempMax, tempMean));
        sb.append(",\"first_errors\":[");
        for (int i = 0; i < firstErrors.size(); i++) {
            if (i > 0) sb.append(',');
            sb.append('"').append(firstErrors.get(i)).append('"');
        }
        sb.append("]}");
        return sb.toString();
    }
}
