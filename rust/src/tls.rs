//! Builds the tonic TLS configuration from a [`TlsConfig`].

use std::sync::Arc;

use rustls::DigitallySignedStruct;
use rustls::SignatureScheme;
use rustls::client::danger::{HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier};
use rustls::pki_types::pem::PemObject;
use rustls::pki_types::{CertificateDer, ServerName, UnixTime};
use tonic::transport::{Certificate, ClientTlsConfig, Endpoint, Identity};

use crate::config::TlsConfig;
use crate::error::{Error, Result};

/// A resolved TLS configuration, ready to apply to endpoints.
#[derive(Clone)]
pub(crate) struct ResolvedTls {
    config: ClientTlsConfig,
    verifier: Option<Arc<dyn ServerCertVerifier>>,
}

impl ResolvedTls {
    /// Platform roots, for `https://` endpoints without a [`TlsConfig`].
    pub(crate) fn default_roots() -> Self {
        ResolvedTls {
            config: ClientTlsConfig::new().with_enabled_roots(),
            verifier: None,
        }
    }

    pub(crate) fn resolve(cfg: &TlsConfig) -> Result<Self> {
        let mut config = ClientTlsConfig::new();
        if let Some(name) = &cfg.server_name {
            config = config.domain_name(name.clone());
        }
        if let Some((cert, key)) = &cfg.identity {
            config = config.identity(Identity::from_pem(cert.read()?, key.read()?));
        }
        if cfg.insecure_skip_verify {
            return Ok(ResolvedTls {
                config,
                verifier: Some(Arc::new(SkipVerify::new())),
            });
        }
        if cfg.ca.is_empty() {
            config = config.with_enabled_roots();
        } else {
            for ca in &cfg.ca {
                let pem = ca.read()?;
                validate_ca(&pem)?;
                config = config.ca_certificate(Certificate::from_pem(pem));
            }
        }
        Ok(ResolvedTls {
            config,
            verifier: None,
        })
    }

    pub(crate) fn apply(&self, endpoint: Endpoint) -> Result<Endpoint> {
        let res = match &self.verifier {
            Some(v) => endpoint.tls_config_with_verifier(self.config.clone(), v.clone()),
            None => endpoint.tls_config(self.config.clone()),
        };
        res.map_err(|e| Error::Config(format!("invalid TLS config: {e}")))
    }
}

/// Requires at least one certificate and that each is usable as a trust anchor.
fn validate_ca(pem: &[u8]) -> Result<()> {
    let mut roots = rustls::RootCertStore::empty();
    for cert in CertificateDer::pem_slice_iter(pem) {
        let cert = cert.map_err(|e| Error::Config(format!("invalid CA certificate PEM: {e}")))?;
        roots
            .add(cert)
            .map_err(|e| Error::Config(format!("unusable CA certificate: {e}")))?;
    }
    if roots.is_empty() {
        return Err(Error::Config("CA file holds no PEM certificate".into()));
    }
    Ok(())
}

/// Accepts any server certificate; used by [`TlsConfig::insecure_skip_verify`].
#[derive(Debug)]
struct SkipVerify {
    schemes: Vec<SignatureScheme>,
}

impl SkipVerify {
    fn new() -> Self {
        // Only the signature algorithms are used; the deprecation concerns the key exchange groups.
        #[allow(deprecated)]
        let provider = rustls::crypto::ring::default_provider();
        SkipVerify {
            schemes: provider
                .signature_verification_algorithms
                .supported_schemes(),
        }
    }
}

impl ServerCertVerifier for SkipVerify {
    fn verify_server_cert(
        &self,
        _end_entity: &CertificateDer<'_>,
        _intermediates: &[CertificateDer<'_>],
        _server_name: &ServerName<'_>,
        _ocsp_response: &[u8],
        _now: UnixTime,
    ) -> std::result::Result<ServerCertVerified, rustls::Error> {
        Ok(ServerCertVerified::assertion())
    }

    fn verify_tls12_signature(
        &self,
        _message: &[u8],
        _cert: &CertificateDer<'_>,
        _dss: &DigitallySignedStruct,
    ) -> std::result::Result<HandshakeSignatureValid, rustls::Error> {
        Ok(HandshakeSignatureValid::assertion())
    }

    fn verify_tls13_signature(
        &self,
        _message: &[u8],
        _cert: &CertificateDer<'_>,
        _dss: &DigitallySignedStruct,
    ) -> std::result::Result<HandshakeSignatureValid, rustls::Error> {
        Ok(HandshakeSignatureValid::assertion())
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        self.schemes.clone()
    }
}
