# Student password policy

Newly bulk-imported students initially sign in with their registration number and their
surname in lowercase as the password. Passwords are case-sensitive. Django stores only a
secure password hash; it does not store the surname as a password value. Existing accounts
and their current credentials are not changed by a bulk import.

Surname passwords are predictable and are not strong credentials. Share each student's
registration number and surname privately, restrict portal access to the school's private
network, and monitor account activity. Django administrators can reset an individual
student's password from the student's user record in Django Admin. Plan to replace surname
passwords with individually assigned credentials when the school can issue them securely.

Teachers and administrators continue to use case-sensitive passwords. Students cannot
change their own passwords in the student-facing portal.
