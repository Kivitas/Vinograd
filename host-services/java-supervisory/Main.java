import java.nio.file.Path;

/**
 * Java supervisory CLI.
 *
 *   report <csv> [--role VIEWER|ANALYST|OPERATOR|ADMIN] [--audit PATH]
 *   selftest
 *
 * Exit codes: 0 ok, 1 denied by RBAC, 2 usage/IO error, 3 selftest failure.
 */
public final class Main {
    public static void main(String[] args) {
        if (args.length == 0) {
            System.err.println("{\"error\":\"usage:report|selftest\"}");
            System.exit(2);
        }
        switch (args[0]) {
            case "report" -> {
                if (args.length < 2) {
                    System.err.println("{\"error\":\"usage:report <csv>\"}");
                    System.exit(2);
                }
                runReport(args);
            }
            case "selftest" -> System.exit(SelfTest.run());
            default -> {
                System.err.println("{\"error\":\"unknown_command\"}");
                System.exit(2);
            }
        }
    }

    private static void runReport(String[] args) {
        Rbac.Role role = Rbac.Role.VIEWER;
        Path audit = Path.of("build", "audit", "java-audit.jsonl");
        for (int i = 2; i < args.length; i++) {
            if ("--role".equals(args[i]) && i + 1 < args.length) {
                try {
                    role = Rbac.Role.valueOf(args[i + 1]);
                } catch (IllegalArgumentException e) {
                    System.err.println("{\"error\":\"unknown_role\"}");
                    System.exit(2);
                }
            } else if ("--audit".equals(args[i]) && i + 1 < args.length) {
                audit = Path.of(args[i + 1]);
            }
        }
        try {
            Rbac.require(role, Rbac.Action.READ_TELEMETRY);
            TelemetryReport report = TelemetryReport.analyse(args[1]);
            Rbac.audit(audit, role, Rbac.Action.READ_TELEMETRY,
                "rows=" + report.rows + " corrupt=" + report.corrupt);
            System.out.println(report.toJson());
            // Corrupt input is reported in the JSON and fails the run so a
            // pipeline cannot mistake it for a clean pass.
            System.exit(report.corrupt == 0 ? 0 : 3);
        } catch (SecurityException e) {
            System.err.println("{\"error\":\"" + e.getMessage() + "\"}");
            System.exit(1);
        } catch (Exception e) {
            System.err.println("{\"error\":\"io:" + e.getMessage().replace("\"", "'") + "\"}");
            System.exit(2);
        }
    }
}
