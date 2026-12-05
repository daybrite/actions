"""Exercise profile policy with synthetic Apple responses; never contact Apple or sign apps."""
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / '.github/actions/sign-package/apple_profile.rb'
FIXTURE = r'''
require 'ostruct'
require 'date'
require 'stringio'
NOW = Time.utc(2026, 12, 5)
APP = 'org.example.synthetic'
TYPE = 'IOS_APP_STORE'
BUNDLE = OpenStruct.new(id: 'bundle', identifier: APP)
$deleted = []
$created = []
$profiles = []
$create_error = nil
$after_conflict = nil
module FixtureAPI
  class BundleId
    def self.all(**_args); [BUNDLE]; end
  end
  class Profile
    def self.all(**_args); $profiles.dup; end
    def self.create(**args)
      $created << args
      if $create_error
        $profiles = $after_conflict if $after_conflict
        raise $create_error
      end
      OpenStruct.new(id: 'created', name: args[:name])
    end
  end
end
def profile(id, expires: NOW + 3600, state: 'ACTIVE', cert: 'cert',
            name: "#{APP} AppStore", bundle: BUNDLE, type: TYPE)
  p = OpenStruct.new(id: id, expiration_date: expires&.iso8601,
                    profile_state: state, certificates: [OpenStruct.new(id: cert)],
                    name: name, bundle_id: bundle, profile_type: type)
  def p.delete!; $deleted << id; end
  p
end
def select(type = TYPE)
  DayAppleProfile.select(api: FixtureAPI, app_id: APP, profile_type: type,
                         certificate_id: 'cert', now: NOW,
                         log: ->(_message) {}, pause: ->(_seconds) {})
end
def check(value)
  raise 'fixture assertion failed' unless value
end
def synthetic_certificate
  key = OpenSSL::PKey::RSA.new(2048)
  cert = OpenSSL::X509::Certificate.new
  cert.version = 2
  cert.serial = 1
  cert.subject = OpenSSL::X509::Name.parse('/CN=Synthetic Distribution/OU=TEAM')
  cert.issuer = cert.subject
  cert.public_key = key.public_key
  cert.not_before = Time.now - 3600
  cert.not_after = Time.now + 3600
  cert.sign(key, OpenSSL::Digest::SHA256.new)
  cert
end
def rejects(message)
  begin
    yield
  rescue StandardError => error
    raise unless error.message.include?(message)
    return
  end
  raise "expected rejection: #{message}"
end
'''


class AppleProfileTests(unittest.TestCase):
    def ruby(self, source):
        result = subprocess.run(['ruby', '-r', str(HELPER), '-e', FIXTURE + source],
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_reuses_longest_lived_exact_certificate_without_mutation(self):
        self.ruby('''
          $profiles = [profile('expired', expires: NOW - 1), profile('valid'),
                       profile('longest', expires: NOW + 7200),
                       profile('other-cert', cert: 'other', expires: NOW + 99999)]
          check(select.id == 'longest')
          check($deleted.empty? && $created.empty?)
        ''')

    def test_expired_duplicates_removed_but_other_profiles_preserved(self):
        self.ruby('''
          $profiles = [profile('expired-one', expires: NOW - 1),
                       profile('expired-two', expires: NOW - 2),
                       profile('managed', expires: NOW - 1, name: "Day #{APP} #{TYPE} old"),
                       profile('manual', expires: NOW - 1, name: 'Manual profile'),
                       profile('unknown', expires: nil),
                       profile('invalid-unexpired', state: 'INVALID'),
                       profile('valid-other-cert', cert: 'other'),
                       profile('other-platform', expires: NOW - 1, type: 'MAC_APP_STORE'),
                       profile('other-app', expires: NOW - 1,
                               bundle: OpenStruct.new(id: 'other', identifier: 'other'))]
          check(select.id == 'created')
          check($deleted == ['expired-one', 'expired-two', 'managed'])
          check($created.first[:certificate_ids] == ['cert'])
          check($created.first[:bundle_id_id] == 'bundle')
          check($created.first[:name].start_with?("Day #{APP} #{TYPE} cert "))
        ''')

    def test_conflict_refresh_reuses_concurrent_replacement(self):
        self.ruby('''
          $create_error = RuntimeError.new('{"status" : "409"}')
          $after_conflict = [profile('concurrent')]
          check(select.id == 'concurrent')
          check($created.length == 1)
        ''')

    def test_persistent_conflicts_are_bounded_and_names_unique(self):
        self.ruby('''
          $create_error = RuntimeError.new('{"status":"409"}')
          rejects('409') { select }
          check($created.length == 3)
          check($created.map { |p| p[:name] }.uniq.length == 3)
        ''')

    def test_authentication_errors_are_not_retried(self):
        self.ruby('''
          $create_error = RuntimeError.new('{"status":"403"}')
          rejects('403') { select }
          check($created.length == 1)
        ''')

    def test_mac_selection_does_not_reuse_ios_profile(self):
        self.ruby('''
          $profiles = [profile('ios'), profile('mac', type: 'MAC_APP_STORE')]
          check(select('MAC_APP_STORE').id == 'mac')
          check($created.empty?)
        ''')

    def test_concurrent_deletion_is_tolerated_but_permission_errors_are_not(self):
        self.ruby('''
          old = profile('old', expires: NOW - 1)
          def old.delete!; raise '{"status":"404"}'; end
          $profiles = [old]
          check(select.id == 'created')
          def old.delete!; raise '{"status":"403"}'; end
          rejects('403') { select }
          check($created.length == 1)
        ''')

    def test_downloaded_profile_is_checked_before_use(self):
        self.ruby('''
          cert = synthetic_certificate
          # Match plist's PData parser: writing DER into a default StringIO
          # preserves its UTF-8 label, unlike StringIO.new(cert.to_der).
          parsed_data = StringIO.new
          parsed_data.write(cert.to_der)
          parsed_data.rewind
          check(parsed_data.string.encoding == Encoding::UTF_8)
          check(parsed_data.string.bytes == cert.to_der.bytes)
          check(parsed_data.string != cert.to_der)
          info = {'ExpirationDate' => (DateTime.now + 1),
                  'TeamIdentifier' => ['TEAM'], 'ApplicationIdentifierPrefix' => ['PREFIX'],
                  'Entitlements' => {'application-identifier' => "PREFIX.#{APP}"},
                  'DeveloperCertificates' => [parsed_data]}
          DayAppleProfile.validate_content(info, APP, 'TEAM', cert)
          DayAppleProfile.validate_content(info.merge('DeveloperCertificates' => [cert.to_der]), APP, 'TEAM', cert)
          rejects('expired') { DayAppleProfile.validate_content(info.merge('ExpirationDate' => DateTime.now - 1), APP, 'TEAM', cert) }
          rejects('team') { DayAppleProfile.validate_content(info, APP, 'WRONG', cert) }
          rejects('app') { DayAppleProfile.validate_content(info, 'org.example.other', 'TEAM', cert) }
          rejects('certificate') { DayAppleProfile.validate_content(info, APP, 'TEAM', synthetic_certificate) }
          rejects('distribution') { DayAppleProfile.validate_content(info.merge('ProvisionedDevices' => []), APP, 'TEAM', cert) }
        ''')

    def test_certificate_is_selected_from_the_imported_keychain_only(self):
        self.ruby('''
          cert = synthetic_certificate
          $pem = cert.to_pem
          fingerprint = Digest::SHA1.hexdigest(cert.to_der).upcase
          $identities = "  1) #{fingerprint} \\\"Synthetic Distribution\\\"\\n"
          def DayAppleProfile.command(*args)
            raise 'wrong keychain' unless args.last == '/synthetic/keychain'
            args[1] == 'find-identity' ? $identities : $pem
          end
          found = DayAppleProfile.imported_certificate('/synthetic/keychain', fingerprint)
          check(found.to_der == cert.to_der)
          found = DayAppleProfile.imported_certificate('/synthetic/keychain', 'Synthetic Distribution')
          check(found.to_der == cert.to_der)
          rejects('not unique') { DayAppleProfile.imported_certificate('/synthetic/keychain', 'unrelated') }
        ''')


if __name__ == '__main__':
    unittest.main()
