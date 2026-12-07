import os


def run(page, context, output_dir):
    page.goto(os.environ['DVM_TEST_PRODUCT_URL'])
    page.get_by_role('heading', name='Private product dashboard').wait_for()
    assert page.evaluate("localStorage.getItem('test_auth')") == 'yes'
    assert any(item['name'] == 'test_auth' and item['value'] == 'yes' for item in context.cookies())
    assert page.evaluate("""() => new Promise(resolve => {
        const request = indexedDB.open('auth-test', 1);
        request.onsuccess = () => {
            const db = request.result;
            const read = db.transaction('tokens').objectStore('tokens').get('auth');
            read.onsuccess = () => { db.close(); resolve(read.result); };
        };
    })""") == 'yes'
    page.wait_for_timeout(500)
