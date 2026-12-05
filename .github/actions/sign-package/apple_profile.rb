# Select a profile for the exact certificate imported by sign-package. Loaded by the
# action's isolated Fastfile, never by an app-owned Fastfile.
require 'base64'
require 'digest'
require 'open3'
require 'openssl'
require 'securerandom'
require 'time'

module DayAppleProfile
  def self.expiration(profile)
    Time.parse(profile.expiration_date.to_s)
  rescue ArgumentError
    nil # An unknown expiration is neither reusable nor permission to delete.
  end

  def self.select(api:, app_id:, profile_type:, certificate_id:, now: Time.now,
                  log: ->(message) { puts message }, pause: ->(seconds) { sleep seconds })
    bundles = api::BundleId.all(filter: { identifier: app_id }).select { |b| b.identifier == app_id }
    raise "Expected one registered bundle ID for #{app_id}; found #{bundles.length}" unless bundles.length == 1

    legacy_name = "#{app_id} AppStore"
    managed_prefix = "Day #{app_id} #{profile_type} "
    3.times do |attempt|
      profiles = api::Profile.all(filter: { profileType: profile_type }, includes: 'bundleId,certificates')
      profiles.select! { |p| p.profile_type == profile_type && p.bundle_id&.id == bundles.first.id }
      reusable = profiles.select do |p|
        expires = expiration(p)
        p.profile_state == 'ACTIVE' && expires && expires > now &&
          Array(p.certificates).any? { |c| c.id == certificate_id }
      end
      profile = reusable.max_by { |p| [expiration(p), p.id] }
      if profile
        log.call("Reusing profile #{profile.id} (#{profile.name}), expires #{profile.expiration_date}")
        return profile
      end

      # Only obsolete profiles in this app/platform's naming scope are removed. Never
      # revoke certificates, delete valid duplicates, or infer expiry from INVALID alone.
      profiles.each do |p|
        expires = expiration(p)
        next unless expires && expires <= now
        next unless p.name == legacy_name || p.name.to_s.start_with?(managed_prefix)

        log.call("Removing expired profile #{p.id} (#{p.name}), expired #{p.expiration_date}")
        begin
          p.delete!
        rescue StandardError => error
          raise unless error.message.match?(/"status"\s*:\s*"404"/)
          log.call("Profile #{p.id} was already removed by another job")
        end
      end

      # Unique names avoid old duplicate-name conflicts and concurrent creation races.
      # Subsequent runs find this profile by bundle/type/certificate, not its name.
      name = "#{managed_prefix}#{certificate_id} #{SecureRandom.uuid}"
      begin
        profile = api::Profile.create(name: name, profile_type: profile_type,
                                      bundle_id_id: bundles.first.id, certificate_ids: [certificate_id])
        log.call("Created profile #{profile.id} (#{name})")
        return profile
      rescue StandardError => error
        raise unless error.message.match?(/"status"\s*:\s*"409"/) && attempt < 2
        log.call('Apple reported a profile conflict; refreshing profiles before retrying')
        pause.call(attempt + 1)
      end
    end
  end

  def self.command(*args)
    stdout, stderr, status = Open3.capture3(*args)
    raise "#{args.first} failed: #{stderr.strip}" unless status.success?
    stdout
  end

  def self.imported_certificate(keychain, identity)
    identities = command('security', 'find-identity', '-v', '-p', 'codesigning', keychain)
                 .scan(/\d+\)\s+([A-Fa-f0-9]{40})\s+"([^"]+)"/)
    matches = identities.select { |sha, name| sha.casecmp(identity).zero? || name == identity }
    raise 'Signing identity is not unique in the imported keychain' unless matches.length == 1

    pem = command('security', 'find-certificate', '-a', '-p', keychain)
    certs = pem.scan(/-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----/m)
               .map { |value| OpenSSL::X509::Certificate.new(value) }
    cert = certs.find { |c| Digest::SHA1.hexdigest(c.to_der).casecmp(matches.first.first).zero? }
    raise 'Cannot find the selected signing certificate in the imported keychain' unless cert
    raise 'The imported signing certificate is expired or not yet valid' unless cert.not_before <= Time.now && cert.not_after > Time.now
    cert
  end

  def self.validate_content(info, app_id, team, certificate)
    raise 'Downloaded profile has expired' unless info.fetch('ExpirationDate').to_time > Time.now
    raise 'Downloaded profile belongs to a different team' unless info.fetch('TeamIdentifier').include?(team)
    entitlements = info.fetch('Entitlements')
    identifier = entitlements['application-identifier'] || entitlements['com.apple.application-identifier']
    expected = info.fetch('ApplicationIdentifierPrefix').map { |prefix| "#{prefix}.#{app_id}" }
    raise 'Downloaded profile belongs to a different app' unless expected.include?(identifier)
    if entitlements['get-task-allow'] || info.key?('ProvisionedDevices') || info['ProvisionsAllDevices']
      raise 'Downloaded profile is not an App Store distribution profile'
    end
    # plist writes DER into a UTF-8 StringIO. Ruby can report unequal strings
    # despite identical bytes when OpenSSL's DER is tagged ASCII-8BIT.
    certificates = info.fetch('DeveloperCertificates').map { |c| (c.respond_to?(:string) ? c.string : c).b }
    raise 'Downloaded profile does not contain the signing certificate' unless certificates.include?(certificate.to_der.b)
  end

  def self.run
    require 'spaceship'
    require 'fastlane_core/provisioning_profile'
    app_id = ENV.fetch('APP_ID')
    type = { 'ios-uikit' => 'IOS_APP_STORE', 'macos-appkit' => 'MAC_APP_STORE' }.fetch(ENV.fetch('TARGET'))
    cert = imported_certificate(ENV.fetch('SIGN_KEYCHAIN'), ENV.fetch('SIGN_ID'))
    team = cert.subject.to_a.find { |name, _value, _kind| name == 'OU' }&.at(1)
    raise 'Signing certificate has no team identifier' if team.to_s.empty?
    requested_team = ENV['APPLE_TEAM'].to_s
    raise 'Signing certificate does not belong to apple-team' unless requested_team.empty? || requested_team == team

    api = Spaceship::ConnectAPI
    api.token = api::Token.from(filepath: ENV.fetch('DAY_PROFILE_API_KEY'))
    types = type == 'IOS_APP_STORE' ? 'DISTRIBUTION,IOS_DISTRIBUTION' : 'DISTRIBUTION,MAC_APP_DISTRIBUTION'
    certificates = api::Certificate.all(filter: { certificateType: types }).select do |c|
      c.valid? && Base64.strict_decode64(c.certificate_content) == cert.to_der
    end
    raise 'The imported distribution certificate is not available in this Apple account' unless certificates.length == 1

    profile = select(api: api, app_id: app_id, profile_type: type, certificate_id: certificates.first.id)
    destination = ENV.fetch('DAY_PROFILE_DEST')
    begin
      File.write(destination, Base64.strict_decode64(profile.profile_content), mode: 'wb', perm: 0o600)
      info = FastlaneCore::ProvisioningProfile.parse(destination)
      validate_content(info, app_id, team, cert)
    rescue StandardError
      File.delete(destination) if File.exist?(destination)
      raise
    end
  end
end
