import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.time.Instant;
import java.util.Map;
import java.util.Set;

/**
 * Role-based access control and audit logging for host-side actions.
 *
 * Note on scope: this is local, in-process authorisation for a ground
 * demonstrator - not an identity provider and not a substitute for real
 * authentication. There are no passwords or tokens here by design; the
 * caller's role must be supplied by the surrounding session, which in
 * production would come from mTLS client certificates or an SSO layer.
 */
public final class Rbac {

    public enum Role { VIEWER, ANALYST, OPERATOR, ADMIN }

    public enum Action {
        READ_TELEMETRY, EXPORT_REPORT, INJECT_FAULT, CHANGE_CONFIG, ADMINISTER
    }

    private static final Map<Role, Set<Action>> MATRIX = Map.of(
        Role.VIEWER, Set.of(Action.READ_TELEMETRY),
        Role.ANALYST, Set.of(Action.READ_TELEMETRY, Action.EXPORT_REPORT),
        Role.OPERATOR, Set.of(Action.READ_TELEMETRY, Action.EXPORT_REPORT, Action.INJECT_FAULT),
        Role.ADMIN, Set.of(Action.values())
    );

    private Rbac() {}

    public static boolean allowed(Role role, Action action) {
        return MATRIX.getOrDefault(role, Set.of()).contains(action);
    }

    /** Throws when the action is not permitted. Deny by default. */
    public static void require(Role role, Action action) {
        if (!allowed(role, action)) {
            throw new SecurityException(
                "denied:" + action + ":role=" + role);
        }
    }

    /** Append one audit line. Never throws into the caller's hot path. */
    public static void audit(Path logFile, Role role, Action action, String detail) {
        String line = String.format(
            "{\"ts\":\"%s\",\"actor\":\"java-supervisory\",\"role\":\"%s\","
            + "\"action\":\"%s\",\"detail\":\"%s\"}%n",
            Instant.now(), role, action, detail.replace("\"", "'"));
        try {
            Path parent = logFile.getParent();
            if (parent != null) Files.createDirectories(parent);
            Files.writeString(logFile, line, StandardCharsets.UTF_8,
                StandardOpenOption.CREATE, StandardOpenOption.APPEND);
        } catch (IOException e) {
            System.err.println("{\"warning\":\"audit_write_failed\",\"reason\":\""
                + e.getMessage().replace("\"", "'") + "\"}");
        }
    }
}
