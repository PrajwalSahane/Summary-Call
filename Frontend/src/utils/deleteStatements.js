export async function deleteStatements(statements, remove) {
    const deleted = []
    const failed = []
    for (const statement of statements) {
        try {
            await remove(statement.id)
            deleted.push(statement.id)
        } catch {
            failed.push(statement)
        }
    }
    return { deleted, failed }
}
