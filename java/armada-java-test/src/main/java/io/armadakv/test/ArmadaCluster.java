/*
 * Copyright JAMF Software, LLC
 */

package io.armadakv.test;

import org.testcontainers.lifecycle.Startable;

import java.net.URI;
import java.util.List;
import java.util.Optional;
import java.util.concurrent.TimeUnit;

public interface ArmadaCluster extends Startable {

    default void restart(long delay, TimeUnit unit) throws InterruptedException {
        stop();

        if (delay > 0) {
            unit.sleep(delay);
        }

        start();
    }

    String clusterName();

    List<URI> clientEndpoints();

    List<URI> peerEndpoints();

    List<ArmadaContainer> containers();

    /**
     * The CA that signed the server certificates when the cluster runs in SSL mode. Clients connecting over TLS
     * trust its certificate.
     *
     * @return the certificate authority, or empty when SSL is disabled
     */
    default Optional<ArmadaCertificateAuthority> certificateAuthority() {
        return Optional.empty();
    }
}
